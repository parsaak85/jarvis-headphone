// XIAO ESP32S3 Sense; Arduino ESP32 3.0.0; OPI PSRAM; hardware CDC.
// Continuous JPEG + PCM after USB provisioning. No wake gate or heartbeat timeout.
#include <Arduino.h>
#include <WiFi.h>
#include <ESP_I2S.h>
#include <freertos/event_groups.h>
#include <lwip/sockets.h>
#include <errno.h>
#include <math.h>
#include "esp_camera.h"
#include "driver/temperature_sensor.h"
#include "thermal_policy.h"

constexpr uint16_t VIDEO_PORT = 8765, AUDIO_PORT = 8766;
constexpr int LED = 21;
constexpr EventBits_t AUDIO_RUN = 1, AUDIO_STOPPED = 2;
constexpr uint32_t FRAME_MS[] = {33, 125, 500}; // VGA targets: 30 / 8 / 2 fps.
constexpr int QUALITY[] = {20, 25, 35};
String ssid, password, host, command;
I2SClass mic;
WiFiClient video;
EventGroupHandle_t events;
temperature_sensor_handle_t tempSensor = nullptr;
bool tempReady = false, running = false, micReady = false, camReady = false;
bool thermalPaused = false, lastTempValid = false;
bool associated = false;
int thermalLevel = 0;
bool fastProfile = false;
uint32_t framePeriodMs() { return thermalLevel == 0 && fastProfile ? 25 : FRAME_MS[thermalLevel]; }
float dieTemp = NAN;
uint32_t frames = 0, audioBytes = 0, lastTelemetry = 0, lastReconnect = 0;
uint32_t captureUs = 0, sendUs = 0, timedFrames = 0;
uint32_t lastCamRetry = 0;
TickType_t lastVideoTick;
portMUX_TYPE metricsMux = portMUX_INITIALIZER_UNLOCKED;

void error(const char *message) { Serial.printf("ERROR %s\n", message); }

bool sendAll(WiFiClient &c, const uint8_t *p, size_t n, uint32_t timeout) {
  uint32_t begin = millis();
  while (n && millis() - begin < timeout) {
    int sent = ::send(c.fd(), p, n, MSG_DONTWAIT);
    if (sent > 0) { p += sent; n -= sent; }
    else if (sent < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR))
      vTaskDelay(pdMS_TO_TICKS(1));
    else return false;
  }
  return n == 0;
}

void cameraStop() {
  video.stop();
  if (camReady) esp_camera_deinit();
  camReady = false;
}

bool cameraStart() {
  if (!psramFound()) { error("OPI PSRAM unavailable"); return false; }
  camera_config_t c = {};
  c.ledc_channel = LEDC_CHANNEL_0; c.ledc_timer = LEDC_TIMER_0;
  c.pin_d0=15; c.pin_d1=17; c.pin_d2=18; c.pin_d3=16;
  c.pin_d4=14; c.pin_d5=12; c.pin_d6=11; c.pin_d7=48;
  c.pin_xclk=10; c.pin_pclk=13; c.pin_vsync=38; c.pin_href=47;
  c.pin_sccb_sda=40; c.pin_sccb_scl=39; c.pin_pwdn=-1; c.pin_reset=-1;
  c.xclk_freq_hz = 20000000;  // Higher-FPS profile; thermal governor remains active.
  c.pixel_format = PIXFORMAT_JPEG;
  c.frame_size = fastProfile ? FRAMESIZE_QVGA : FRAMESIZE_VGA;
  c.jpeg_quality = QUALITY[thermalLevel];
  // JPEG continuous capture overlaps acquisition with transmission.
  // Warm/hot modes also reduce acquisition work, not just transmitted frames.
  c.fb_count = thermalLevel == 0 ? 2 : 1; c.fb_location = CAMERA_FB_IN_PSRAM;
  c.grab_mode = thermalLevel == 0 ? CAMERA_GRAB_LATEST : CAMERA_GRAB_WHEN_EMPTY;
  esp_err_t result = esp_camera_init(&c);
  camReady = result == ESP_OK;
  if (!camReady) Serial.printf("ERROR Camera init 0x%x; retrying\n", result);
  else Serial.printf("INFO Camera sensor PID 0x%x, XCLK 20 MHz\n", esp_camera_sensor_get()->id.PID);
  lastVideoTick = xTaskGetTickCount();
  return camReady;
}

void audioTask(void *) {
  static uint8_t buffer[3200];  // 100 ms, 16 kHz, signed 16-bit mono.
  WiFiClient client;
  for (;;) {
    xEventGroupWaitBits(events, AUDIO_RUN, pdFALSE, pdFALSE, portMAX_DELAY);
    while (xEventGroupGetBits(events) & AUDIO_RUN) {
      size_t n = mic.readBytes(reinterpret_cast<char *>(buffer), sizeof(buffer));
      if (!(xEventGroupGetBits(events) & AUDIO_RUN)) break;
      if (!n) { vTaskDelay(pdMS_TO_TICKS(10)); continue; }
      if (WiFi.status() != WL_CONNECTED) { vTaskDelay(pdMS_TO_TICKS(100)); continue; }
      if (!client.connected()) {
        client.stop();
        if (!client.connect(host.c_str(), AUDIO_PORT, 300)) {
          vTaskDelay(pdMS_TO_TICKS(500)); continue;
        }
        client.setNoDelay(true);
      }
      if (!sendAll(client, buffer, n, 300)) client.stop();
      else { portENTER_CRITICAL(&metricsMux); audioBytes += n; portEXIT_CRITICAL(&metricsMux); }
    }
    client.stop();
    xEventGroupSetBits(events, AUDIO_STOPPED);
  }
}

void stopTest() {
  running = false;
  xEventGroupClearBits(events, AUDIO_RUN);
  if (micReady && !(xEventGroupWaitBits(events, AUDIO_STOPPED, pdFALSE, pdFALSE,
                                      pdMS_TO_TICKS(2500)) & AUDIO_STOPPED)) {
    error("Audio stop stalled; rebooting"); ESP.restart();
  }
  if (micReady) mic.end();
  micReady = false;
  cameraStop();
  WiFi.disconnect(true); WiFi.mode(WIFI_OFF);
  associated = false;
  digitalWrite(LED, HIGH);
  Serial.println("STATE STOPPED");
}

void startTest() {
  if (running) return;
  IPAddress target;
  if (!ssid.length() || !target.fromString(host)) { error("Configure Wi-Fi and HOST first"); return; }
  if (!tempReady) { error("Temperature sensor unavailable; cannot start thermal test"); return; }
  thermalLevel = 0; thermalPaused = false;
  mic.setPinsPdmRx(42, 41);
  micReady = mic.begin(I2S_MODE_PDM_RX, 16000, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO);
  if (!micReady) { error("Microphone init failed"); return; }
  WiFi.mode(WIFI_STA); WiFi.setSleep(false); WiFi.setAutoReconnect(true);
  WiFi.begin(ssid.c_str(), password.c_str());
  running = true;
  xEventGroupClearBits(events, AUDIO_STOPPED);
  xEventGroupSetBits(events, AUDIO_RUN);
  lastTelemetry = 0; lastCamRetry = millis() - 5000;
  digitalWrite(LED, LOW);
  Serial.println("STATE CONNECTING");
}

void readCommands() {
  while (Serial.available()) {
    char ch = Serial.read();
    if (ch == '\r') continue;
    if (ch != '\n') { if (command.length() < 256) command += ch; continue; }
    String text = command; command = "";
    if (text == "STATUS") Serial.println("JARVIS_SENSE_V5");
    else if (text == "STOP") stopTest();
    else if (text == "START") startTest();
    else if (text == "PROFILE VGA" || text == "PROFILE QVGA") {
      bool requestedFast = text == "PROFILE QVGA";
      if (requestedFast != fastProfile) {
        cameraStop();
        fastProfile = requestedFast;
        lastCamRetry = millis() - 5000;
      }
    }
    else if (!running && text.startsWith("SSID ")) ssid = text.substring(5);
    else if (!running && text.startsWith("PASSWORD ")) password = text.substring(9);
    else if (!running && text.startsWith("HOST ")) host = text.substring(5);
  }
}

void thermalCheckAndReport() {
  float t = NAN;
  lastTempValid = tempReady && temperature_sensor_get_celsius(tempSensor, &t) == ESP_OK && isfinite(t);
  dieTemp = lastTempValid ? t : NAN;
  ThermalDecision next = thermalDecision(t, thermalLevel, thermalPaused, lastTempValid);
  bool changed = thermalLevel != next.level;
  thermalLevel = next.level; thermalPaused = next.pause;
  if (thermalPaused) cameraStop();
  else if (camReady && changed) {
    cameraStop();  // Reconfigure capture buffering and quality for this thermal level.
    lastCamRetry = millis() - 5000;
  }
  uint32_t count;
  portENTER_CRITICAL(&metricsMux); count = audioBytes; portEXIT_CRITICAL(&metricsMux);
  Serial.print("TELEMETRY {\"die_c\":");
  if (lastTempValid) Serial.print(t, 1); else Serial.print("null");
  Serial.printf(",\"uptime_ms\":%lu,\"running\":%s,\"wifi\":%s,\"camera\":%s,"
                "\"mic\":%s,\"level\":%d,\"thermal_pause\":%s,\"target_fps\":%u,"
                "\"quality\":%d,\"rssi\":%d,\"heap\":%u,\"frames\":%lu,\"audio_bytes\":%lu,\"profile\":\"%s\","
                "\"capture_ms\":%.2f,\"send_ms\":%.2f}\n",
                millis(), running ? "true":"false", WiFi.status()==WL_CONNECTED ? "true":"false",
                camReady ? "true":"false", micReady ? "true":"false", thermalLevel,
                thermalPaused ? "true":"false", 1000 / framePeriodMs(), QUALITY[thermalLevel],
                WiFi.status()==WL_CONNECTED ? WiFi.RSSI():0, ESP.getFreeHeap(), frames, count,
                fastProfile ? "QVGA":"VGA", timedFrames ? captureUs / (1000.0 * timedFrames) : 0.0,
                timedFrames ? sendUs / (1000.0 * timedFrames) : 0.0);
  captureUs = sendUs = timedFrames = 0;
}

void setup() {
  pinMode(LED, OUTPUT); digitalWrite(LED, HIGH);
  Serial.begin(115200);
  setCpuFrequencyMhz(160);
  // Explicit 20..100 C range covers the experimental 88 C trip threshold.
  temperature_sensor_config_t tc = TEMPERATURE_SENSOR_CONFIG_DEFAULT(20, 100);
  tempReady = temperature_sensor_install(&tc, &tempSensor) == ESP_OK;
  if (tempReady) tempReady = temperature_sensor_enable(tempSensor) == ESP_OK;
  events = xEventGroupCreate();
  if (!events) { error("Event allocation failed"); while (true) delay(1000); }
  xEventGroupSetBits(events, AUDIO_STOPPED);
  if (xTaskCreatePinnedToCore(audioTask, "audio", 6144, nullptr, 2, nullptr, 1) != pdPASS) {
    error("Audio task allocation failed"); while (true) delay(1000);
  }
  Serial.println("JARVIS_SENSE_V5");
  Serial.println("STATE WAITING_FOR_USB_CONFIG");
}

void loop() {
  readCommands();
  if (millis() - lastTelemetry >= 2000 || lastTelemetry == 0) {
    lastTelemetry = millis(); thermalCheckAndReport();
  }
  if (!running) { vTaskDelay(pdMS_TO_TICKS(50)); return; }
  if (WiFi.status() != WL_CONNECTED) {
    associated = false;
    if (millis() - lastReconnect > 10000) { lastReconnect = millis(); WiFi.reconnect(); }
    vTaskDelay(pdMS_TO_TICKS(100)); return;
  }
  // Apply after association so the power-saving setting actually reaches the radio.
  if (!associated) {
    WiFi.setTxPower(WIFI_POWER_11dBm);
    associated = true;
    Serial.println("STATE STREAMING");
  }
  if (!camReady && !thermalPaused && millis() - lastCamRetry >= 5000) {
    lastCamRetry = millis(); cameraStart();
  }
  if (!camReady) { vTaskDelay(pdMS_TO_TICKS(50)); return; }
  if (!video.connected()) {
    video.stop();
    if (!video.connect(host.c_str(), VIDEO_PORT, 300)) { vTaskDelay(pdMS_TO_TICKS(500)); return; }
    video.setNoDelay(true);
  }
  uint32_t acquiredAt = micros();
  camera_fb_t *fb = esp_camera_fb_get();
  uint32_t acquiredUs = micros() - acquiredAt;
  if (fb) {
    uint32_t n = fb->len;
    uint8_t h[4] = {uint8_t(n>>24), uint8_t(n>>16), uint8_t(n>>8), uint8_t(n)};
    uint32_t sendingAt = micros();
    bool ok = sendAll(video, h, 4, 500) && sendAll(video, fb->buf, n, 500);
    captureUs += acquiredUs; sendUs += micros() - sendingAt; timedFrames++;
    esp_camera_fb_return(fb);
    if (!ok) video.stop(); else frames++;
  }
  TickType_t period = pdMS_TO_TICKS(framePeriodMs());
  // If acquisition/transmission already used the frame period, yield once.
  // Adding a full period here would unnecessarily halve a saturated stream.
  if (xTaskGetTickCount() - lastVideoTick >= period) {
    lastVideoTick = xTaskGetTickCount();
    vTaskDelay(pdMS_TO_TICKS(1));
  } else {
    vTaskDelayUntil(&lastVideoTick, period);
  }
}
