import json
import re
from html import unescape
from pathlib import Path
from urllib.parse import parse_qs, quote, urljoin, urlparse, urlsplit, urlunsplit
from urllib.request import Request, urlopen


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Safari/537.36"
)

SAVE_DIR = Path("./download")


def normalize_url(url: str) -> str:
    url = unescape(url.strip())
    if "\\u" in url or "\\x" in url:
        try:
            url = url.encode("utf-8").decode("unicode_escape")
        except Exception:
            pass
    return url.strip()


def prepare_request_url(url: str) -> str:
    url = normalize_url(url)
    parts = urlsplit(url)

    path = quote(parts.path, safe="/%")
    query = quote(parts.query, safe="=&%")
    fragment = quote(parts.fragment, safe="%")

    return urlunsplit((
        parts.scheme,
        parts.netloc,
        path,
        query,
        fragment,
    ))


def fetch_html(url: str, timeout: int = 20) -> str:
    req = Request(
        prepare_request_url(url),
        headers={
            "User-Agent": USER_AGENT,
            "Referer": "https://www.bing.com/",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
    )
    with urlopen(req, timeout=timeout) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        return resp.read().decode(charset, errors="ignore")


def unique_keep_order(items: list[str]) -> list[str]:
    seen = set()
    result = []
    for item in items:
        item = normalize_url(item)
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def extract_array(html: str, key: str, page_url: str) -> list[str]:
    pattern = re.compile(rf'"{re.escape(key)}"\s*:\s*(\[[^\]]*\])', re.DOTALL)
    match = pattern.search(html)
    if not match:
        return []

    try:
        raw_list = json.loads(match.group(1))
    except json.JSONDecodeError:
        return []

    urls = []
    for item in raw_list:
        if isinstance(item, str):
            urls.append(urljoin(page_url, normalize_url(item)))
    return urls


def extract_from_background(html: str, page_url: str) -> list[str]:
    pattern = re.compile(
        r'background-image\s*:\s*url\((["\']?)(.*?)\1\)',
        re.IGNORECASE
    )
    urls = []
    for match in pattern.finditer(html):
        raw = normalize_url(match.group(2))
        if raw:
            urls.append(urljoin(page_url, raw))
    return urls


def extract_from_preload(html: str, page_url: str) -> list[str]:
    pattern = re.compile(
        r'<link[^>]+rel=["\']preload["\'][^>]+as=["\']image["\'][^>]+href=["\'](.*?)["\']',
        re.IGNORECASE
    )
    urls = []
    for match in pattern.finditer(html):
        raw = normalize_url(match.group(1))
        if raw:
            urls.append(urljoin(page_url, raw))
    return urls


def extract_carousel_length(html: str) -> int | None:
    match = re.search(r'"CarouselLength"\s*:\s*(\d+)', html)
    return int(match.group(1)) if match else None


def extract_image_urls_from_one_html(html: str, page_url: str) -> list[str]:
    # 优先直接用 FullScreenUrls
    urls = extract_array(html, "FullScreenUrls", page_url)

    # 如果没拿到，再退回 background/preload
    if not urls:
        urls.extend(extract_from_background(html, page_url))
        urls.extend(extract_from_preload(html, page_url))

    urls = unique_keep_order(urls)

    # 只保留真正的 Spotlight 背景图
    urls = [u for u in urls if "/th?id=OBTQ." in normalize_url(u)]
    return unique_keep_order(urls)


def collect_all_image_urls(html: str, start_url: str) -> list[str]:
    image_urls = extract_image_urls_from_one_html(html, start_url)
    carousel_len = extract_carousel_length(html)

    # 当前页已经够全，就直接返回
    if carousel_len is not None and len(image_urls) >= carousel_len:
        return image_urls

    # 不够再抓 HiderUrls
    hider_urls = extract_array(html, "HiderUrls", start_url)

    for hider_url in hider_urls:
        try:
            sub_html = fetch_html(hider_url)
            sub_urls = extract_image_urls_from_one_html(sub_html, hider_url)
            image_urls.extend(sub_urls)
            image_urls = unique_keep_order(image_urls)

            if carousel_len is not None and len(image_urls) >= carousel_len:
                break
        except Exception as e:
            print(f"[警告] 子页面抓取失败: {hider_url}")
            print(f"       原因: {e}")

    return unique_keep_order(image_urls)


def guess_extension(url: str, content_type: str | None = None) -> str:
    if content_type:
        content_type = content_type.lower()
        if "jpeg" in content_type or "jpg" in content_type:
            return ".jpg"
        if "png" in content_type:
            return ".png"
        if "webp" in content_type:
            return ".webp"
        if "gif" in content_type:
            return ".gif"

    lower = url.lower()
    for ext in [".jpg", ".jpeg", ".png", ".webp", ".gif"]:
        if ext in lower:
            return ext

    return ".jpg"


def make_filename(url: str, ext: str) -> str:
    parsed = urlparse(normalize_url(url))

    tail = Path(parsed.path).name
    if tail and tail not in {"th", "/"}:
        tail = re.sub(r"[^A-Za-z0-9._-]+", "_", tail)
        if tail.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
            return tail
        return tail + ext

    image_id = parse_qs(parsed.query).get("id", [None])[0]
    if image_id:
        image_id = re.sub(r"[^A-Za-z0-9._-]+", "_", image_id)
        return image_id + ext

    return "image" + ext


def get_output_path(save_dir: Path, filename: str) -> Path:
    path = save_dir / filename
    if not path.exists():
        return path

    stem, suffix = path.stem, path.suffix
    i = 1
    while True:
        candidate = save_dir / f"{stem}_{i}{suffix}"
        if not candidate.exists():
            return candidate
        i += 1


def download_image(url: str, save_dir: Path, timeout: int = 30) -> None:
    req = Request(
        prepare_request_url(url),
        headers={
            "User-Agent": USER_AGENT,
            "Referer": "https://www.bing.com/",
        },
    )
    with urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        content_type = resp.headers.get("Content-Type")

    ext = guess_extension(url, content_type)
    filename = make_filename(url, ext)
    out_path = get_output_path(save_dir, filename)
    out_path.write_bytes(data)
    print(f"[完成] {out_path}")


def main():
    url = input("请输入网页地址：").strip()
    if not url:
        print("网页地址不能为空。")
        return

    SAVE_DIR.mkdir(parents=True, exist_ok=True)

    print(f"[1/3] 正在获取网页源码: {url}")
    html = fetch_html(url)

    print("[2/3] 正在提取轮播背景图链接...")
    image_urls = collect_all_image_urls(html, url)

    if not image_urls:
        print("没有找到任何轮播背景图链接。")
        return

    print(f"共找到 {len(image_urls)} 张图片：")
    for i, image_url in enumerate(image_urls, start=1):
        print(f"{i:02d}. {image_url}")

    print("[3/3] 开始下载...")
    success, failed = 0, 0

    for image_url in image_urls:
        try:
            download_image(image_url, SAVE_DIR)
            success += 1
        except Exception as e:
            failed += 1
            print(f"[失败] {image_url}")
            print(f"       原因: {e}")

    print("\n下载结束")
    print(f"成功: {success}")
    print(f"失败: {failed}")
    print(f"保存目录: {SAVE_DIR.resolve()}")


if __name__ == "__main__":
    main()