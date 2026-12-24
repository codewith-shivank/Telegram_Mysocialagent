"""Provider interface, SSRF-safe public web monitor, official adapters, and deterministic simulator."""

import asyncio
import ipaddress
import re
import socket
import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

MAX_REDIRECTS = 5
MAX_WEB_BYTES = 262144
REQUEST_TIMEOUT = 10.0

SOFT_DELETE_MARKERS = (
    "this page isn't available",
    "this page is not available",
    "sorry, this page isn't available",
    "content unavailable",
    "this post has been removed",
    "page not found",
    "404 not found",
    "video unavailable",
    "account suspended",
)

METADATA_IPS = {
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("100.100.100.200"),
    ipaddress.ip_address("fd00:ec2::254"),
}
CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


@dataclass(frozen=True)
class ProviderOutcome:
    state: str  # ACTIVE | UNAVAILABLE | UNKNOWN | UNSUPPORTED
    definitive: bool = False
    reason: str = ""
    evidence: str = ""
    retry_after: int | None = None
    counts: dict | None = None


def is_public_ip(ip_str):
    ip = ipaddress.ip_address(ip_str)
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if ip in METADATA_IPS or ip in CGNAT_NET:
        return False
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


async def resolve_and_validate_host(hostname, port, resolver=None):
    """Resolve hostname and verify every returned IP is public. Returns list of validated IPs."""
    if not hostname or hostname.lower() in ("localhost", "localhost.localdomain"):
        raise ValueError("Blocked host.")
    # Reject raw disallowed IP literals directly
    try:
        ipaddress.ip_address(hostname.strip("[]"))
    except ValueError:
        pass
    else:
        if not is_public_ip(hostname.strip("[]")):
            raise ValueError("Blocked non-public IP address.")
        return [hostname.strip("[]")]

    loop = asyncio.get_running_loop()
    if resolver is not None:
        infos = await resolver(hostname, port)
    else:
        infos = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    ips = []
    for _, _, _, _, sockaddr in infos:
        ip = sockaddr[0].split("%")[0]
        if not is_public_ip(ip):
            raise ValueError("Blocked non-public resolved IP.")
        if ip not in ips:
            ips.append(ip)
    if not ips:
        raise ValueError("No public address resolved.")
    return ips


class SafePinnedTransport(httpx.AsyncHTTPTransport):
    """Connects only to pre-validated IP addresses for both HTTP and HTTPS.

    The URL host is replaced by the validated IP while ``Host`` and TLS SNI/certificate
    verification keep the original hostname, so DNS cannot be re-resolved after validation.
    """

    def __init__(self, validated_ip, **kwargs):
        super().__init__(**kwargs)
        self.validated_ip = validated_ip

    async def handle_async_request(self, request):
        host = request.url.host
        if isinstance(host, bytes):
            host = host.decode("ascii")
        host_header = request.headers.get("host") or request.url.netloc.decode("ascii")
        request.headers["host"] = host_header
        ip_host = f"[{self.validated_ip}]" if ":" in self.validated_ip else self.validated_ip
        request.url = request.url.copy_with(host=ip_host)
        if request.url.scheme == "https":
            extensions = dict(request.extensions or {})
            extensions["sni_hostname"] = host
            request.extensions = extensions
        return await super().handle_async_request(request)


async def check_public_web(url, *, transport=None, resolver=None):
    """SSRF-safe HTTP(S) check with per-hop DNS/IP validation, redirect/size limits."""
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        u = urlsplit(current)
        if u.scheme not in ("http", "https") or not u.hostname or u.username is not None:
            return ProviderOutcome("UNKNOWN", reason="invalid_url")
        port = u.port or (443 if u.scheme == "https" else 80)
        try:
            ips = await resolve_and_validate_host(u.hostname, port, resolver=resolver)
        except (ValueError, OSError):
            return ProviderOutcome("UNKNOWN", reason="blocked_or_unresolvable_host")

        hop_transport = transport or SafePinnedTransport(ips[0])
        close_transport = transport is None
        try:
            async with httpx.AsyncClient(
                timeout=REQUEST_TIMEOUT,
                follow_redirects=False,
                trust_env=False,
                transport=hop_transport,
            ) as client:
                async with client.stream(
                    "GET",
                    current,
                    headers={"User-Agent": "MySocialAgentWatch/1.0 (+public-check)"},
                ) as response:
                    status = response.status_code
                    if 300 <= status < 400 and response.headers.get("location"):
                        nxt = urljoin(current, response.headers["location"])
                        nu = urlsplit(nxt)
                        orig_path = urlsplit(url).path.strip("/")
                        if orig_path and nu.hostname == u.hostname and nu.path.strip("/") in ("", "login", "signin"):
                            return ProviderOutcome(
                                "UNAVAILABLE",
                                definitive=False,
                                reason="homepage_redirect",
                                evidence=f"HTTP {status} -> {nu.path or '/'}",
                            )
                        current = nxt
                        continue
                    if status == 410:
                        return ProviderOutcome("UNAVAILABLE", definitive=True, reason="http_410_gone", evidence="HTTP 410")
                    if status == 404:
                        return ProviderOutcome("UNAVAILABLE", definitive=False, reason="http_404", evidence="HTTP 404")
                    if status in (401, 403, 429) or status >= 500:
                        retry = response.headers.get("retry-after")
                        retry_sec = int(retry) if retry and retry.isdigit() else None
                        return ProviderOutcome(
                            "UNKNOWN",
                            reason=f"http_{status}",
                            evidence=f"HTTP {status}",
                            retry_after=retry_sec,
                        )
                    if status != 200:
                        return ProviderOutcome("UNKNOWN", reason=f"http_{status}", evidence=f"HTTP {status}")
                    buf = bytearray()
                    async for chunk in response.aiter_bytes():
                        buf.extend(chunk)
                        if len(buf) >= MAX_WEB_BYTES:
                            break
                    text = buf[:MAX_WEB_BYTES].decode("utf-8", errors="ignore").lower()
                    for marker in SOFT_DELETE_MARKERS:
                        if marker in text:
                            return ProviderOutcome(
                                "UNAVAILABLE",
                                definitive=False,
                                reason="soft_deleted",
                                evidence=marker,
                            )
                    return ProviderOutcome("ACTIVE", reason="http_200", evidence="HTTP 200")
        except httpx.HTTPError as exc:
            return ProviderOutcome("UNKNOWN", reason=type(exc).__name__)
        finally:
            if close_transport:
                await hop_transport.aclose()
    return ProviderOutcome("UNKNOWN", reason="too_many_redirects")


async def check_reddit_post(url, *, transport=None, resolver=None):
    """Official public Reddit JSON inspection separating mod removal from throttling/errors.

    Redirects are followed manually with per-hop DNS/IP validation when using the real
    network transport, so a Reddit redirect cannot reach an internal address.
    """
    current = urlsplit(url)
    path = current.path.rstrip("/")
    if not path.endswith(".json"):
        path += ".json"
    current = urlunsplit(("https", "www.reddit.com", path, "", ""))
    for _ in range(MAX_REDIRECTS + 1):
        hop_transport = transport
        if hop_transport is None:
            u = urlsplit(current)
            if u.scheme not in ("http", "https") or not u.hostname or u.username is not None:
                return ProviderOutcome("UNKNOWN", reason="invalid_url")
            try:
                ips = await resolve_and_validate_host(
                    u.hostname, u.port or (443 if u.scheme == "https" else 80), resolver=resolver
                )
            except (ValueError, OSError):
                return ProviderOutcome("UNKNOWN", reason="blocked_or_unresolvable_host")
            hop_transport = SafePinnedTransport(ips[0])
        try:
            async with httpx.AsyncClient(
                timeout=REQUEST_TIMEOUT, follow_redirects=False, trust_env=False, transport=hop_transport
            ) as client:
                r = await client.get(current, headers={"User-Agent": "MySocialAgentWatch/1.0"})
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
            return ProviderOutcome("UNKNOWN", reason="reddit_unavailable")
        finally:
            if transport is None:
                await hop_transport.aclose()
        if 300 <= r.status_code < 400 and r.headers.get("location"):
            current = urljoin(current, r.headers["location"])
            continue
        if r.status_code == 404:
            return ProviderOutcome("UNAVAILABLE", definitive=False, reason="reddit_404", evidence="HTTP 404")
        if r.status_code in (401, 403, 429) or r.status_code >= 500:
            ra = r.headers.get("retry-after")
            return ProviderOutcome(
                "UNKNOWN",
                reason=f"reddit_http_{r.status_code}",
                retry_after=int(ra) if ra and ra.isdigit() else None,
            )
        if r.status_code != 200:
            return ProviderOutcome("UNKNOWN", reason=f"reddit_http_{r.status_code}")
        try:
            data = r.json()
            post = data[0]["data"]["children"][0]["data"]
        except (ValueError, KeyError, IndexError, TypeError):
            return ProviderOutcome("UNKNOWN", reason="reddit_unavailable")
        cat = post.get("removed_by_category")
        if cat:
            return ProviderOutcome(
                "UNAVAILABLE",
                definitive=(cat in ("moderator", "reddit", "deleted", "author")),
                reason=f"removed_by_{cat}",
                evidence=f"removed_by_category={cat}",
            )
        if post.get("selftext") in ("[removed]", "[deleted]") or post.get("author") == "[deleted]":
            return ProviderOutcome("UNAVAILABLE", definitive=True, reason="reddit_deleted", evidence="deleted")
        return ProviderOutcome("ACTIVE", reason="reddit_ok", evidence="present")
    return ProviderOutcome("UNKNOWN", reason="too_many_redirects")


async def check_youtube(url, target_type, api_key, *, transport=None):
    """Official YouTube Data API v3 check when YOUTUBE_API_KEY is configured."""
    if not api_key:
        return ProviderOutcome("UNSUPPORTED", reason="Requires YOUTUBE_API_KEY")
    u = urlsplit(url)
    params = {"key": api_key, "part": "status,snippet" if target_type == "video" else "statistics,snippet"}
    endpoint = "videos" if target_type == "video" else "channels"
    if target_type == "video":
        m = re.search(r"v=([\w-]+)", u.query)
        vid = m.group(1) if m else u.path.strip("/").split("/")[-1]
        params["id"] = vid
    else:
        seg = u.path.strip("/")
        if seg.startswith("@"):
            params["forHandle"] = seg
        elif seg.startswith("channel/"):
            params["id"] = seg.split("/", 1)[1]
        else:
            params["forUsername"] = seg.split("/")[-1]
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, trust_env=False, transport=transport) as c:
            r = await c.get(f"https://www.googleapis.com/youtube/v3/{endpoint}", params=params)
        if r.status_code in (403, 429) or r.status_code >= 500:
            return ProviderOutcome("UNKNOWN", reason=f"youtube_http_{r.status_code}")
        items = r.json().get("items", [])
        if not items:
            return ProviderOutcome("UNAVAILABLE", definitive=False, reason="youtube_not_found")
        item = items[0]
        if target_type == "video" and item.get("status", {}).get("privacyStatus") == "private":
            return ProviderOutcome("UNAVAILABLE", definitive=False, reason="youtube_private")
        return ProviderOutcome("ACTIVE", reason="youtube_ok")
    except (httpx.HTTPError, ValueError, TypeError):
        return ProviderOutcome("UNKNOWN", reason="youtube_error")


def platform_capabilities(platform, target_type, env=None):
    """Describe official requirements and current local availability without fabricating signals."""
    import os
    env = env or os.environ
    if platform == "web":
        return True, "Public HTTP(S) check (SSRF-protected)"
    if platform == "reddit":
        return True, "Official Reddit public post JSON (moderator removal detection)"
    if platform == "youtube":
        if env.get("YOUTUBE_API_KEY"):
            return True, "Official YouTube Data API v3"
        return False, "Requires YOUTUBE_API_KEY (official Data API v3)"
    if platform == "instagram":
        if target_type == "story":
            return False, "Stories expire in 24h and require authorized Instagram login/API scopes"
        if target_type in ("post", "reel"):
            return False, "Requires owned media permission via Instagram Graph API"
        if env.get("INSTAGRAM_ACCESS_TOKEN"):
            return True, "Authorized Instagram professional profile Graph API (linked account only)"
        return False, "Requires authorized Instagram API token"
    if platform == "facebook":
        return False, "Requires an official Facebook Pages API check adapter"
    if platform == "tiktok":
        return False, "Requires an official TikTok API check adapter"
    if platform == "whatsapp_presence":
        return False, "Live WhatsApp number presence requires an approved provider adapter (simulation only)"
    return False, "Unsupported platform"


class SimulatedProvider:
    """Deterministic simulator for development, demos, and automated tests."""

    def __init__(self, script=None):
        # script maps canonical_key or watch_id -> list[ProviderOutcome] or callable(watch) -> ProviderOutcome
        self.script = script if script is not None else {}
        self.calls = []

    async def check(self, watch):
        self.calls.append((watch["id"], watch["canonical_key"]))
        entry = self.script.get(watch["canonical_key"]) or self.script.get(watch["id"])
        if callable(entry):
            return entry(watch)
        if isinstance(entry, list):
            if entry:
                return entry.pop(0)
            return ProviderOutcome("ACTIVE", reason="sim_default_end")
        if isinstance(entry, ProviderOutcome):
            return entry
        return ProviderOutcome("ACTIVE", reason="sim_active")


def _instagram_handle(url):
    """Extract the profile handle from a stored Instagram watch source."""
    u = urlsplit(url or "")
    seg = u.path.strip("/").split("/")[0].lstrip("@").lower()
    if u.scheme in ("http", "https") and re.fullmatch(r"[a-z0-9._]{1,30}", seg):
        return seg
    return ""


async def run_provider_check(watch, *, simulator=None, env=None, web_transport=None, resolver=None):
    """Dispatch check to simulator or verified official provider interface."""
    started = time.monotonic()
    if simulator is not None:
        outcome = await simulator.check(watch)
        return outcome, max(1, round((time.monotonic() - started) * 1000))

    import os
    env = env or os.environ
    platform = watch["platform"]
    target_type = watch["target_type"]
    url = watch["handle_or_url"]

    if platform == "web":
        outcome = await check_public_web(url, transport=web_transport, resolver=resolver)
    elif platform == "reddit":
        outcome = await check_reddit_post(url, transport=web_transport, resolver=resolver)
    elif platform == "youtube":
        outcome = await check_youtube(url, target_type, env.get("YOUTUBE_API_KEY", ""), transport=web_transport)
    elif platform == "instagram" and target_type == "profile" and env.get("INSTAGRAM_ACCESS_TOKEN"):
        # Official Graph API checks only the single professional account behind the token.
        expected = _instagram_handle(url)
        token = env["INSTAGRAM_ACCESS_TOKEN"]
        ver = env.get("INSTAGRAM_API_VERSION", "v24.0")
        fb_id = env.get("INSTAGRAM_FACEBOOK_IG_ID", "")
        endpoint = f"https://graph.facebook.com/{ver}/{fb_id}" if fb_id else f"https://graph.instagram.com/{ver}/me"
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, trust_env=False, transport=web_transport) as c:
                r = await c.get(endpoint, params={"fields": "id,username,followers_count,follows_count,media_count"}, headers={"Authorization": "Bearer " + token})
            if r.status_code == 200:
                data = r.json()
                username = str(data.get("username") or "").lower()
                if not expected or not str(data.get("id", "")).isdigit():
                    outcome = ProviderOutcome("UNSUPPORTED", reason="instagram_target_unrecognized")
                elif username != expected:
                    outcome = ProviderOutcome(
                        "UNSUPPORTED",
                        reason="instagram_target_not_authorized",
                        evidence=f"Token authorizes @{username or 'unknown'} only",
                    )
                else:
                    outcome = ProviderOutcome("ACTIVE", reason="ig_graph_ok", counts=data)
            elif r.status_code in (400, 401, 403, 429) or r.status_code >= 500:
                outcome = ProviderOutcome("UNKNOWN", reason=f"ig_http_{r.status_code}")
            else:
                outcome = ProviderOutcome("UNKNOWN", reason="ig_unknown")
        except (httpx.HTTPError, ValueError, TypeError):
            outcome = ProviderOutcome("UNKNOWN", reason="ig_network_error")
    else:
        _, reason = platform_capabilities(platform, target_type, env)
        outcome = ProviderOutcome("UNSUPPORTED", reason=reason)

    return outcome, max(1, round((time.monotonic() - started) * 1000))
