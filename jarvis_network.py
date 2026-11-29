"""Network helpers: honor the Windows proxy for internet, bypass it for Ollama."""
import urllib.parse
import urllib.request


def internet_proxy():
    proxy = urllib.request.getproxies().get('https') or urllib.request.getproxies().get('http')
    if not proxy:
        return None
    parsed = urllib.parse.urlsplit(proxy if '://' in proxy else 'http://' + proxy)
    if parsed.hostname in ('127.0.0.1', 'localhost', '::1'):
        parsed = parsed._replace(scheme='http')
    return urllib.parse.urlunsplit(parsed)


def internet_opener():
    proxy = internet_proxy()
    return urllib.request.build_opener(urllib.request.ProxyHandler(
        {'http': proxy, 'https': proxy} if proxy else {}))


def local_opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))
