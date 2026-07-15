"""
나영님 본인 블로그 게시글을 모아 '말투/분위기' 참고용 코퍼스를 만든다.

카테고리 벤치마킹(blog_discovery / popular_post_analyzer)은 "다른 블로거"의
주제·제목·구조 통계만 모으고 본문은 저장하지 않는 것과 달리, 이건 나영님
본인 소유 콘텐츠라 저작권 문제가 없으므로 원문 전체를 그대로 저장해도 된다.
Phase 3(draft_generator)에서 이 코퍼스를 프롬프트에 few-shot 예시로 넣어
"이 말투로 써줘" 하는 식으로 쓴다. 사실 정보(사진+장소)와는 무관하게 순수
문체 참고용이라는 점을 draft_generator 쪽에서도 명시해야 한다.

전체 글(수백 개)을 다 긁으면 말투 패턴이 계속 반복돼서 비효율적이라,
'전체보기'(categoryNo=0) 목록을 최신순으로 페이지네이션하면서 카테고리별로
최대 per_category개씩만 모아 전체 말투/분위기를 대표하는 샘플을 만든다.

구현 노트: PostList.naver?categoryNo=0 목록 페이지는 한 페이지에 게시글
3개씩, 카테고리 라벨(.blog2_series) + 제목(.se-title-text) + 본문
(.se-main-container)이 같은 순서로 나란히 렌더링돼서 개별 글 페이지를
따로 열지 않고도 한 번의 방문으로 다 뽑을 수 있다. div[id^="post-view"]의
id가 곧 logNo.

실행: python crawler/user_voice_extractor.py <blog_id> [카테고리당 개수(기본 6)]
"""

import json
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parent.parent
OUTPUT_DIR = BASE_DIR / "storage" / "voice_reference"

MAX_PAGES = 40  # 안전장치: 무한 루프 방지용 상한
POSTS_PER_PAGE = 3


class PageFetchError(Exception):
    """일시적 네트워크/타임아웃 오류. '진짜 마지막 페이지'와 구분하기 위한 예외."""


def fetch_page_posts(blog_id, page_no, browser):
    """전체보기 목록의 한 페이지에서 (log_no, category, title, text) 목록을 가져온다.
    빈 리스트는 '이 페이지엔 글이 없다(=마지막 페이지 지남)'는 뜻이고,
    일시적 오류는 PageFetchError로 구분해서 던진다 (호출부에서 재시도 판단)."""
    page = browser.new_page()
    try:
        page.goto(
            f"https://blog.naver.com/PostList.naver?blogId={blog_id}&categoryNo=0"
            f"&from=postList&currentPage={page_no}",
            wait_until="domcontentloaded",
            timeout=20000,
        )
        page.wait_for_selector('div[id^="post-view"]', timeout=15000)

        post_ids = page.eval_on_selector_all(
            'div[id^="post-view"]', "els => els.map(e => e.id)"
        )
        categories = page.eval_on_selector_all(
            ".blog2_series", "els => els.map(e => e.innerText.trim())"
        )
        titles = page.eval_on_selector_all(
            ".se-title-text", "els => els.map(e => e.innerText.trim())"
        )
        bodies = page.eval_on_selector_all(
            ".se-main-container", "els => els.map(e => e.innerText)"
        )

        posts = []
        for i, post_id in enumerate(post_ids):
            match = re.match(r"post-view(\d+)", post_id)
            if not match:
                continue
            posts.append(
                {
                    "log_no": match.group(1),
                    "category": categories[i] if i < len(categories) else None,
                    "title": titles[i] if i < len(titles) else None,
                    "text": bodies[i] if i < len(bodies) else None,
                }
            )
        return posts
    except Exception as exc:
        # post-view가 진짜 하나도 없어서 못 찾은 건지(마지막 페이지),
        # 일시적 타임아웃인지 구분: 페이지 텍스트에 "글이 없습니다" 류 안내가
        # 있으면 마지막 페이지로 보고 빈 리스트, 아니면 일시 오류로 취급.
        try:
            body_text = page.inner_text("body")
        except Exception:
            body_text = ""
        if body_text and post_id_absent_message(body_text):
            return []
        raise PageFetchError(f"page {page_no} 조회 실패: {exc}") from exc
    finally:
        page.close()


def post_id_absent_message(body_text):
    return "글이 없습니다" in body_text or "등록된 글이 없습니다" in body_text


def build_voice_profile(blog_id, per_category=6):
    posts_by_category = {}
    seen_log_nos = set()
    stale_pages = 0  # 연속으로 미달 카테고리에 새 글이 안 채워진 페이지 수

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            for page_no in range(1, MAX_PAGES + 1):
                page_posts = None
                for attempt in range(3):
                    try:
                        page_posts = fetch_page_posts(blog_id, page_no, browser)
                        break
                    except PageFetchError as exc:
                        print(f"[user_voice_extractor] {exc} (재시도 {attempt + 1}/3)")
                        time.sleep(2.0)

                if page_posts is None:
                    print(f"[user_voice_extractor] page {page_no} 재시도 3회 모두 실패, 다음 페이지로 넘어갑니다.")
                    continue

                if not page_posts:
                    print(f"[user_voice_extractor] page {page_no}에서 더 이상 글이 없어 중단합니다.")
                    break

                new_found = False
                progressed = False
                for post in page_posts:
                    if post["log_no"] in seen_log_nos:
                        continue
                    seen_log_nos.add(post["log_no"])
                    new_found = True

                    if not post.get("text"):
                        continue
                    category = post.get("category") or "미분류"
                    bucket = posts_by_category.setdefault(category, [])
                    if len(bucket) < per_category:
                        bucket.append(post)
                        progressed = True

                if not new_found:
                    print(f"[user_voice_extractor] page {page_no}에서 새 글을 못 찾아 중단합니다.")
                    break

                stale_pages = 0 if progressed else stale_pages + 1
                if stale_pages >= 5:
                    print(f"[user_voice_extractor] {stale_pages}페이지 연속 목표치 미달 카테고리에 진전이 없어 중단합니다.")
                    break

                time.sleep(1.0)
        finally:
            browser.close()

    posts = [post for bucket in posts_by_category.values() for post in bucket]
    if not posts:
        print(f"[user_voice_extractor] '{blog_id}' 글을 하나도 수집하지 못했습니다.")
        return None

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUTPUT_DIR / f"{blog_id}.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"blog_id": blog_id, "posts": posts}, f, ensure_ascii=False, indent=2)

    print(
        f"[user_voice_extractor] '{blog_id}' 글 {len(posts)}개 "
        f"(카테고리 {len(posts_by_category)}개: {list(posts_by_category.keys())}) 저장 -> {out_path}"
    )
    return out_path


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("사용법: python crawler/user_voice_extractor.py <blog_id> [카테고리당 개수]")
        sys.exit(1)

    target_blog_id = sys.argv[1]
    target_per_category = int(sys.argv[2]) if len(sys.argv) > 2 else 6
    build_voice_profile(target_blog_id, target_per_category)
