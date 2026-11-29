#pragma once
// Experimental DIE temperatures; not enclosure/skin safety limits.
struct ThermalDecision { int level; bool pause; };
constexpr ThermalDecision thermalDecision(float t, int level, bool paused, bool valid) {
  if (!valid || t != t || t < 0 || t > 125) return {level, true};
  if (t >= 88) return {2, true};
  if (paused && t >= 70) return {level, true};
  if (t >= 80) return {2, false};
  if (level == 2 && t >= 76) return {2, false};
  if (t >= 70) return {1, false};
  if (t < 62) return {0, false};
  return {level == 2 ? 1 : level, false};
}
static_assert(thermalDecision(71, 0, false, true).level == 1, "warm throttle");
static_assert(thermalDecision(81, 1, false, true).level == 2, "hot throttle");
static_assert(thermalDecision(77, 2, false, true).level == 2, "hot hysteresis");
static_assert(thermalDecision(75, 2, false, true).level == 1, "hot recovery");
static_assert(thermalDecision(65, 1, false, true).level == 1, "warm hysteresis");
static_assert(thermalDecision(61, 1, false, true).level == 0, "normal recovery");
static_assert(thermalDecision(88, 2, false, true).pause, "thermal pause");
static_assert(thermalDecision(70, 2, true, true).pause, "cooldown hysteresis");
static_assert(!thermalDecision(69, 2, true, true).pause, "cooldown recovery");
static_assert(thermalDecision(40, 0, false, false).pause, "invalid sensor pauses camera");
