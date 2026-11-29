"""Install Jarvis dependencies, optionally retrying broken DNS via HTTPS.

The fallback exists only inside this installer process. TLS certificate and
package hash checks remain enabled. No Windows DNS configuration is modified.
"""
import argparse
import json
import os
from pathlib import Path
import socket
import sys
import urllib.parse
import urllib.request


def enable_dns_fallback():
    original = socket.getaddrinfo
    cache = {}
    allowed = {'pypi.org', 'files.pythonhosted.org', 'alphacephei.com'}

    def resolve(host, port, family=0, type=0, proto=0, flags=0):
        try:
            return original(host, port, family, type, proto, flags)
        except socket.gaierror:
            name = host.decode() if isinstance(host, bytes) else host
            if name not in allowed:
                raise
            if name not in cache:
                url = 'https://1.1.1.1/dns-query?' + urllib.parse.urlencode({'name': name, 'type': 'A'})
                request = urllib.request.Request(url, headers={'Accept': 'application/dns-json'})
                with urllib.request.urlopen(request, timeout=15) as response:
                    result = json.load(response)
                addresses = [r['data'] for r in result.get('Answer', []) if r.get('type') == 1]
                if not addresses:
                    raise OSError(f'HTTPS DNS lookup returned no IPv4 address for {name}')
                cache[name] = addresses
                print(f'Installer: resolved {name} through HTTPS DNS', flush=True)
            results = []
            for address in cache[name]:
                results.extend(original(address, port, socket.AF_INET, type, proto, flags))
            return results
    socket.getaddrinfo = resolve


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dns-fallback', action='store_true')
    parser.add_argument('--packages-only', action='store_true')
    args = parser.parse_args()
    # Windows stores the same plain HTTP CONNECT proxy for HTTP and HTTPS.
    # urllib can label the HTTPS entry 'https://', which old pip cannot handle
    # for a local proxy. Normalize the transport in this process only.
    proxy = urllib.request.getproxies().get('https', '')
    parsed = urllib.parse.urlsplit(proxy)
    if parsed.hostname in ('127.0.0.1', 'localhost', '::1') and parsed.scheme == 'https':
        proxy = urllib.parse.urlunsplit(parsed._replace(scheme='http'))
        os.environ['HTTPS_PROXY'] = proxy
        os.environ['HTTP_PROXY'] = proxy
        print('Installer: using the configured local HTTP CONNECT proxy.', flush=True)
    if args.dns_fallback:
        enable_dns_fallback()
    from pip._internal.cli.main import main as pip_main
    proxy_args = ['--proxy', proxy] if proxy else []
    code = pip_main(['install', *proxy_args, '--disable-pip-version-check', '--timeout', '45', '--retries', '2',
                     '-r', str(Path(__file__).with_name('requirements.txt'))])
    if code:
        return code
    if not args.packages_only:
        from setup_voice import main as install_model
        install_model()
        from setup_natural_voice import main as install_natural_voice
        install_natural_voice()
    return 0


if __name__ == '__main__':
    sys.exit(main())
