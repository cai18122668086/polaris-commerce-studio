"""Import one public video through the EveryInfra social media API."""

import http.client
import ipaddress
import re
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import SplitResult, urljoin, urlsplit, urlunsplit

import httpx

from .config import Settings
from .ecom_ref_routes import MAX_REMAKE_SECONDS, VIDEO_BYTES
from .ecom_video_provider import _secret
from .errors import ApiError

API_URL = "https://api-cn.everyinfra.com/api/v1/social"
SHARE_URL = re.compile(r"""https?://[^\s<>"'，。；！？、【】（）《》]+""", re.I)
CHUNK_SIZE = 2 * 1024 * 1024
CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)")


@dataclass(frozen=True)
class Platform:
    label: str
    hosts: frozenset[str]
    short_hosts: frozenset[str]
    cdns: tuple[str, ...]
    action: str = "video"
    share_path: str = ""


PLATFORMS = {
    "douyin": Platform(
        "抖音",
        frozenset(
            {"douyin.com", "www.douyin.com", "m.douyin.com", "www.iesdouyin.com"}
        ),
        frozenset({"v.douyin.com"}),
        (
            "douyinvod.com",
            "douyinvod.cn",
            "douyin.com",
            "bytecdn.cn",
            "zjcdn.com",
            "byteimg.com",
        ),
        "media_links",
    ),
    "xiaohongshu": Platform(
        "小红书",
        frozenset({"xiaohongshu.com", "www.xiaohongshu.com", "m.xiaohongshu.com"}),
        frozenset({"xhslink.com", "www.xhslink.com"}),
        ("rednotecdn.com", "xhscdn.com", "xiaohongshu.com"),
    ),
    "weibo": Platform(
        "微博",
        frozenset({"weibo.com", "www.weibo.com", "m.weibo.cn"}),
        frozenset({"t.cn"}),
        ("weibocdn.com", "weibo.com", "sinaimg.cn", "sinaimg.com"),
    ),
    "toutiao": Platform(
        "今日头条",
        frozenset({"toutiao.com", "www.toutiao.com", "m.toutiao.com"}),
        frozenset({"v.toutiao.com"}),
        ("zjcdn.com", "toutiaovod.com", "toutiaovod.cn", "douyinvod.com", "bytecdn.cn"),
        share_path=r"/is/[A-Za-z0-9_-]+/?",
    ),
    "tiktok": Platform(
        "TikTok",
        frozenset({"tiktok.com", "www.tiktok.com", "m.tiktok.com"}),
        frozenset({"vm.tiktok.com", "vt.tiktok.com"}),
        ("tiktokcdn.com", "tiktokcdn-us.com", "tiktokcdn-eu.com", "tiktokv.us"),
        "video_download",
        r"/t/[A-Za-z0-9]+/?",
    ),
    "instagram": Platform(
        "Instagram",
        frozenset({"instagram.com", "www.instagram.com", "m.instagram.com"}),
        frozenset(),
        ("cdninstagram.com", "fbcdn.net"),
        "post",
        r"/share/(?:reel/|p/)?[A-Za-z0-9_-]+/?",
    ),
    "snapchat": Platform(
        "Snapchat Spotlight",
        frozenset({"snapchat.com", "www.snapchat.com"}),
        frozenset({"t.snapchat.com"}),
        ("sc-cdn.net",),
    ),
}


def _https_url(url: str) -> SplitResult:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or "\\" in url
        or any(ord(char) < 33 or ord(char) == 127 for char in url)
        or len(url) > 8192
    ):
        raise ValueError("Invalid HTTPS URL")
    return parsed._replace(fragment="")


def parse_share_text(text: str) -> tuple[str, str]:
    links = {}
    for match in SHARE_URL.finditer(text):
        try:
            value = re.sub(r"^http:", "https:", match[0].rstrip(".,;!)][}"), flags=re.I)
            parsed = _https_url(value)
        except ValueError:
            continue
        for name, platform in PLATFORMS.items():
            if parsed.hostname in platform.hosts | platform.short_hosts:
                links[parsed.geturl()] = name
                break
    if not links:
        raise ApiError(422, "REPLICA_LINK_INVALID", "请粘贴受支持平台的公开视频链接。")
    if len(links) != 1:
        raise ApiError(422, "REPLICA_LINK_MULTIPLE", "每次请粘贴一条视频链接。")
    url, name = next(iter(links.items()))
    return name, url


def _canonical_path(name: str, url: SplitResult) -> str | None:
    path = url.path
    if name == "douyin" and (
        match := re.fullmatch(r"/(?:share/)?video/(\d{10,25})/?", path)
    ):
        return f"https://www.douyin.com/video/{match[1]}"
    if name == "xiaohongshu" and re.fullmatch(
        r"/(?:explore|discovery/item)/[a-fA-F0-9]{24}/?", path
    ):
        return urlunsplit(
            ("https", "www.xiaohongshu.com", path.rstrip("/"), url.query, "")
        )
    if name == "tiktok" and re.fullmatch(r"/@[\w.-]+/video/\d{15,21}/?", path):
        return f"https://www.tiktok.com{path.rstrip('/')}"
    if name == "weibo":
        if match := re.fullmatch(r"/tv/show/1034(?::|%3[aA])(\d{8,25})/?", path):
            return f"https://weibo.com/tv/show/1034:{match[1]}"
        if match := re.fullmatch(
            r"/(?:2/)?(?:status|detail)/([A-Za-z0-9]{5,25})/?", path
        ):
            return f"https://m.weibo.cn/detail/{match[1]}"
        if re.fullmatch(r"/\d{5,25}/[A-Za-z0-9]{5,25}/?", path):
            return f"https://weibo.com{path.rstrip('/')}"
    if name == "toutiao" and (
        match := re.fullmatch(r"/(?:(?:video|item|group)/|i)(\d{12,25})/?", path)
    ):
        return f"https://www.toutiao.com/video/{match[1]}/"
    if name == "instagram" and (
        match := re.fullmatch(
            r"/(?:(?!share/)[A-Za-z0-9_.]+/)?(reel|p)/([A-Za-z0-9_-]{5,32})/?", path
        )
    ):
        return f"https://www.instagram.com/{match[1]}/{match[2]}/"
    if name == "snapchat" and (
        match := re.fullmatch(
            r"/(?:@[A-Za-z0-9_.-]+/)?spotlight/([A-Za-z0-9_=-]{10,256})/?", path
        )
    ):
        return f"https://www.snapchat.com/spotlight/{match[1]}"
    return None


class PublicHTTPS(http.client.HTTPSConnection):
    """Connect to the validated address while verifying TLS for the URL host."""

    def __init__(self, host: str, address: str, timeout: float) -> None:
        self.tls_context = ssl.create_default_context()
        super().__init__(host, timeout=timeout, context=self.tls_context)
        self.address = address

    def connect(self) -> None:
        raw = socket.create_connection((self.address, 443), self.timeout)
        try:
            self.sock = self.tls_context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def _public_addresses(host: str) -> list[str]:
    addresses = sorted(
        {
            str(result[4][0])
            for result in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        }
    )
    if not addresses or any(
        not ip.is_global or ip.is_multicast
        for ip in map(ipaddress.ip_address, addresses)
    ):
        raise ValueError("Expected public DNS addresses")
    return addresses


def _target(url: SplitResult) -> str:
    return urlunsplit(("", "", url.path or "/", url.query, ""))


def _canonical_post(name: str, value: str) -> str:
    platform = PLATFORMS[name]
    try:
        for _ in range(4):
            url = _https_url(value)
            host = url.hostname
            if host in platform.hosts and (post := _canonical_path(name, url)):
                return post
            if not host or not (
                host in platform.short_hosts
                or host in platform.hosts
                and platform.share_path
                and re.fullmatch(platform.share_path, url.path)
            ):
                break
            with closing(
                PublicHTTPS(host, _public_addresses(host)[0], 8)
            ) as connection:
                connection.request(
                    "GET", _target(url), headers={"User-Agent": "Mozilla/5.0"}
                )
                response = connection.getresponse()
                location = response.getheader("Location")
                if response.status not in (301, 302, 303, 307, 308) or not location:
                    break
            value = urljoin(value, location)
    except (ValueError, OSError, http.client.HTTPException):
        pass
    raise ApiError(422, "REPLICA_LINK_UNRESOLVED", "请粘贴具体的公开视频作品链接。")


def _too_large() -> ApiError:
    return ApiError(422, "REPLICA_VIDEO_TOO_LARGE", "原片最大 200 MB。")


def _lookup_video(name: str, url: str, key: str) -> str:
    params: dict[str, list[str] | str | bool]
    params = {"urls": [url]} if name in ("douyin", "instagram") else {"url": url}
    if name == "douyin":
        params["fresh"] = True
    try:
        response = httpx.post(
            API_URL,
            headers={"Authorization": f"Bearer {key}"},
            json={"platform": name, "action": PLATFORMS[name].action, "params": params},
            timeout=httpx.Timeout(45, connect=8),
            trust_env=False,
            follow_redirects=False,
        )
        if response.status_code in (404, 422):
            raise ApiError(
                422, "REPLICA_LINK_NO_VIDEO", "没有找到可导入的视频，请检查链接。"
            )
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict):
            raise ValueError("Invalid EveryInfra response")
    except (httpx.HTTPError, ValueError):
        raise ApiError(
            502, "REPLICA_LINK_PROVIDER_UNAVAILABLE", "链接解析暂不可用，请稍后重试。"
        ) from None
    row = body.get("results")
    if isinstance(row, list):
        row = row[0] if row else None
    if not isinstance(row, dict):
        raise ApiError(
            422, "REPLICA_LINK_NO_VIDEO", "没有找到可导入的视频，请检查链接。"
        )
    media = row.get("media_url" if name == "snapchat" else "video_url")
    if not isinstance(media, str) or not media:
        raise ApiError(
            422, "REPLICA_LINK_NO_VIDEO", "没有找到可导入的视频，请检查链接。"
        )
    duration = row.get("duration_seconds") or row.get("duration_sec")
    if duration is None and isinstance(row.get("duration_ms"), (int, float)):
        duration = row["duration_ms"] / 1000
    if isinstance(duration, (int, float)) and duration > MAX_REMAKE_SECONDS + 0.5:
        raise ApiError(422, "REPLICA_VIDEO_TOO_LONG", "请使用 60 秒以内的参考视频。")
    size = row.get("video_size_bytes") or row.get("size_bytes")
    if isinstance(size, (int, float)) and size > VIDEO_BYTES:
        raise _too_large()
    return media


def _video_stream(
    response: http.client.HTTPResponse, destination: Path, deadline: float
) -> None:
    size = response.getheader("Content-Length")
    if size and (not size.isdecimal() or not 0 < int(size) <= VIDEO_BYTES):
        raise _too_large()
    written = 0
    with destination.open("xb") as stream:
        while chunk := response.read1(64 * 1024):
            written += len(chunk)
            if written > VIDEO_BYTES:
                raise _too_large()
            if time.monotonic() > deadline:
                raise TimeoutError()
            stream.write(chunk)
    if not written or size and written != int(size):
        raise ValueError("Incomplete video")


def _download(name: str, media: str, destination: Path) -> None:
    if name in ("weibo", "toutiao"):
        media = (
            "https:" + media
            if media.startswith("//")
            else re.sub(r"^http:", "https:", media, flags=re.I)
        )
    url = _https_url(media)
    host = url.hostname
    if not host or not any(
        host == domain or host.endswith("." + domain) for domain in PLATFORMS[name].cdns
    ):
        raise ValueError("Unexpected video CDN")
    addresses = _public_addresses(host)
    headers = {
        "Accept": "video/mp4,application/octet-stream",
        "Accept-Encoding": "identity",
        "User-Agent": "Mozilla/5.0",
    }
    if name in ("douyin", "weibo"):
        headers["Referer"] = (
            "https://www.douyin.com/" if name == "douyin" else "https://weibo.com/"
        )
    deadline = time.monotonic() + 180

    def fetch_range(
        start: int, end: int, validator: str | None = None, *, first: bool = False
    ) -> tuple[bytes, int, str | None] | None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError()
        request_headers = {**headers, "Range": f"bytes={start}-{end}"}
        if validator:
            request_headers["If-Range"] = validator
        with closing(
            PublicHTTPS(
                host,
                addresses[(start // CHUNK_SIZE) % len(addresses)],
                min(15, remaining),
            )
        ) as connection:
            connection.request("GET", _target(url), headers=request_headers)
            response = connection.getresponse()
            if response.getheader("Content-Encoding", "identity").lower() not in (
                "",
                "identity",
            ):
                raise ValueError("Unexpected video encoding")
            if response.status == 200 and first:
                _video_stream(response, destination, deadline)
                return None
            match = CONTENT_RANGE.fullmatch(response.getheader("Content-Range", ""))
            if response.status != 206 or match is None:
                raise ValueError("Invalid range response")
            low, high, size = map(int, match.groups())
            if size > VIDEO_BYTES:
                raise _too_large()
            if not 0 <= low <= high < size or (low, high) != (
                start,
                min(end, size - 1),
            ):
                raise ValueError("Invalid video range")
            length = high - low + 1
            etag = response.getheader("ETag")
            if (
                response.getheader("Content-Length", str(length)) != str(length)
                or validator
                and validator != etag
            ):
                raise ValueError("Video range changed")
            data = response.read(length + 1)
            if len(data) != length or time.monotonic() > deadline:
                raise ValueError("Incomplete range")
            return data, size, etag if etag and not etag.startswith("W/") else None

    if name == "xiaohongshu":
        first_range = fetch_range(0, CHUNK_SIZE - 1, first=True)
        if first_range is None:
            return
        data, size, etag = first_range

        def next_range(start: int) -> bytes:
            part = fetch_range(start, start + CHUNK_SIZE - 1, etag)
            if part is None or part[1] != size:
                raise ValueError("Video range changed")
            return part[0]

        with (
            destination.open("xb") as stream,
            ThreadPoolExecutor(max_workers=4) as pool,
        ):
            stream.write(data)
            for start in range(CHUNK_SIZE, size, 4 * CHUNK_SIZE):
                for part in pool.map(
                    next_range,
                    range(start, min(size, start + 4 * CHUNK_SIZE), CHUNK_SIZE),
                ):
                    stream.write(part)
        return

    with closing(PublicHTTPS(host, addresses[0], 20)) as connection:
        connection.request("GET", _target(url), headers=headers)
        response = connection.getresponse()
        if response.status != 200 or response.getheader(
            "Content-Encoding", "identity"
        ).lower() not in ("", "identity"):
            raise ValueError("Invalid video response")
        _video_stream(response, destination, deadline)


def download_reference(
    settings: Settings, name: str, url: str, destination: Path
) -> None:
    key = _secret(
        settings.video_replica_everyinfra_api_key,
        settings.video_replica_everyinfra_api_key_file,
    )
    if not key:
        raise ApiError(
            503, "REPLICA_LINK_UNAVAILABLE", "链接导入暂不可用，请上传原片。"
        )
    media = _lookup_video(name, _canonical_post(name, url), key)
    try:
        _download(name, media, destination)
    except (ValueError, OSError, http.client.HTTPException):
        raise ApiError(
            502,
            "REPLICA_LINK_DOWNLOAD_FAILED",
            "视频暂时无法下载，请换个链接或上传原片。",
        ) from None
