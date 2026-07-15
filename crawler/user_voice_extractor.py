"""
나영님 본인 블로그의 최근 글을 모아 '말투/분위기' 참고용 코퍼스를 만든다.

카테고리 벤치마킹(blog_discovery / popular_post_analyzer)은 "다른 블로거"의
주제·제목·구조 통계만 모으고 본문은 저장하지 않는 것과 달리, 이건 나영님
본인 소유 콘텐츠라 저작권 문제가 없으므로 원문 전체를 그대로 저장해도 된다.
Phase 3(draft_generator)에서 이 코퍼스를 프롬프트에 few-shot 예시로 넣어
"이 말투로 써줘" 하는 식으로 쓴다. 사실 정보(사진+장소)와는 무관하게 순수
문체 참고용이라는 점을 draft_generator 쪽에서도 명시해야 한다.

실행: python crawler/user_voice_extractor.py <blog_id> [count]
"""

import json
import re
import sys
import time
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parent.parent
OUTPUT_DIR = BASE_DIR / "storage" / "voice_reference"

RSS_URL = "https://rss.blog.naver.com/{blog_id}.xml"
ITEM_RE = re.compile(
    r"<item>.*?<category><!\[CDATA\[(?P<category>.*?)\]\]></category>"
    r".*?<title><!\[CDATA\[(?P<title>.*?)\]\]></title>"
    r".*?<link><!\[CDATA\[https://blog\.naver\.com/(?P<blog_id>[^/]+)/(?P<log_no>\d+)"
    r".*?<pubDate>(?P<pub_date>.*?)</pubDate>",
    re.DOTALL,
)


def fetch_recent_posts(blog_id, count=10):
    """RSS에서 최근 글의 (title, category, log_no, pub_date) 목록을 가져온다."""
    resp = requests.get(RSS_URL.format(blog_id=blog_id), timeout=10)
    resp.raise_for_status()
    resp.encoding = "utf-8"

    posts = []
    for match in ITEM_RE.finditer(resp.text):
        posts.append(
            {
                "title": match.group("title"),
                "category": match.group("category"),
                "log_no": match.group("log_no"),
                "pub_date": match.group("pub_date"),
            }
        )
        if len(posts) >= count:
            break
    return posts


def fetch_post_full_text(blog_id, log_no, browser):
    page = browser.new_page()
    try:
        page.goto(
            f"https://blog.naver.com/{blog_id}/{log_no}",
            wait_until="networkidle",
            timeout=20000,
        )
        page.wait_for_timeout(1000)
        frame = page.frame(name="mainFrame")
        if frame is None:
            return None
        try:
            el = frame.wait_for_selector(".se-main-container", timeout=5000)
        except Exception:
            return None
        return el.inner_text()
    except Exception as exc:
        print(f"[user_voice_extractor] {blog_id}/{log_no} 본문 수집 실패: {exc}")
        return None
    finally:
        page.close()


def build_voice_profile(blog_id, count=10):
    posts = fetch_recent_posts(blog_id, count)
    if not posts:
        print(f"[user_voice_extractor] '{blog_id}' RSS에서 글을 찾지 못했습니다.")
        return None

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            for post in posts:
                post["text"] = fetch_post_full_text(blog_id, post["log_no"], browser)
                time.sleep(1.0)
        finally:
            browser.close()

    posts = [p for p in posts if p.get("text")]

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUTPUT_DIR / f"{blog_id}.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"blog_id": blog_id, "posts": posts}, f, ensure_ascii=False, indent=2)

    print(f"[user_voice_extractor] '{blog_id}' 글 {len(posts)}개 저장 -> {out_path}")
    return out_path


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("사용법: python crawler/user_voice_extractor.py <blog_id> [count]")
        sys.exit(1)

    target_blog_id = sys.argv[1]
    target_count = int(sys.argv[2]) if len(sys.argv) > 2 else 10
    build_voice_profile(target_blog_id, target_count)
