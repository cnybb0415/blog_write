"""
네이버 블로그 홈(blog.naver.com/{blogId})에 공개 노출된 방문자수/이웃수 위젯을 파싱한다.

주의:
- 위젯은 블로그 주인이 켜둔 경우에만 존재한다. 없으면 None을 반환하고 랭킹에서 제외한다.
- 로그인, 캡차 우회, 비공개 통계 추정은 절대 하지 않는다.
- 블로그 스킨마다 위젯 마크업이 달라서 정규식 패턴이 실제 블로그에서 안 맞을 수 있다.
  첫 실행 후 샘플 블로그 몇 개로 결과를 확인하고 패턴을 보강해야 한다.
"""

import random
import re
import time

from playwright.sync_api import sync_playwright

_NUM = r"[\d,]+"

# 스킨마다 마크업이 달라서 텍스트 기반으로 넓게 매칭한다.
TODAY_PATTERNS = [
    re.compile(rf"오늘\s*({_NUM})\s*/?\s*전체\s*({_NUM})"),
    re.compile(rf"오늘\s*[:\-]?\s*({_NUM})"),
]
TOTAL_ONLY_PATTERN = re.compile(rf"전체\s*[:\-]?\s*({_NUM})")
NEIGHBOR_PATTERNS = [
    re.compile(rf"블로그\s*이웃\s*({_NUM})\s*명"),
    re.compile(rf"전체\s*이웃\s*({_NUM})\s*명"),
    re.compile(rf"이웃\s*({_NUM})\s*명"),
]


def _to_int(text):
    return int(text.replace(",", ""))


def _extract_stats_from_text(text):
    today_visitors = None
    total_visitors = None
    neighbor_count = None

    for pattern in TODAY_PATTERNS:
        match = pattern.search(text)
        if match:
            groups = match.groups()
            today_visitors = _to_int(groups[0])
            if len(groups) > 1:
                total_visitors = _to_int(groups[1])
            break

    if total_visitors is None:
        match = TOTAL_ONLY_PATTERN.search(text)
        if match:
            total_visitors = _to_int(match.group(1))

    for pattern in NEIGHBOR_PATTERNS:
        match = pattern.search(text)
        if match:
            neighbor_count = _to_int(match.group(1))
            break

    return today_visitors, total_visitors, neighbor_count


def fetch_blog_stats(blog_id, settings, browser=None):
    """
    blog_id: 네이버 블로그 아이디 (blog.naver.com/{blog_id})
    settings: config/settings.json의 "blog_stats_crawl" 섹션
    browser: 재사용할 playwright Browser 인스턴스 (없으면 새로 열고 닫음)

    반환값: dict(blog_id, today_visitors, total_visitors, neighbor_count).
            방문자수 위젯은 옵트인이라 없는 블로그가 흔하다 — 그런 경우 해당
            필드만 None으로 채워서 반환하고(제외하지 않음), 이웃수도 못 찾는 등
            아무 신호도 못 찾았을 때만 전체를 None으로 반환해 랭킹에서 제외한다.

    구현 노트: 네이버 블로그의 방문자 위젯은 mainFrame 안에 있지 않고
    blog.naverblogwidget.com/ExternalWidgetRender.naver 로 로드되는 별도
    iframe에 렌더링된다. 그래서 페이지 안의 모든 frame을 순회하며 텍스트를
    검사한다. 일부 오래된 스킨은 숫자를 이미지(스프라이트)로 그리는 카운터를
    쓰는데, 이런 경우는 텍스트로 읽을 수 없어 None을 반환한다 (OCR 등 우회는
    하지 않음 — 스펙 상 "위젯 없으면 null 처리"와 동일하게 취급).
    """
    own_browser = browser is None
    ctx_manager = None
    if own_browser:
        ctx_manager = sync_playwright().start()
        browser = ctx_manager.chromium.launch(headless=settings.get("headless", True))

    try:
        page = browser.new_page()
        page.set_default_timeout(settings.get("timeout_ms", 15000))
        page.goto(f"https://blog.naver.com/{blog_id}", wait_until="networkidle")
        page.wait_for_timeout(1000)

        today_visitors = total_visitors = neighbor_count = None
        for frame in page.frames:
            try:
                body_text = frame.inner_text("body", timeout=2000)
            except Exception:
                continue
            if not body_text:
                continue

            t, tot, n = _extract_stats_from_text(body_text)
            today_visitors = today_visitors if today_visitors is not None else t
            total_visitors = total_visitors if total_visitors is not None else tot
            neighbor_count = neighbor_count if neighbor_count is not None else n

            if today_visitors is not None and total_visitors is not None and neighbor_count is not None:
                break

        page.close()

        if today_visitors is None and total_visitors is None and neighbor_count is None:
            return None

        return {
            "blog_id": blog_id,
            "today_visitors": today_visitors,
            "total_visitors": total_visitors,
            "neighbor_count": neighbor_count,
        }
    except Exception as exc:
        print(f"[blog_stats_parser] {blog_id} 파싱 실패: {exc}")
        return None
    finally:
        if own_browser:
            browser.close()
            ctx_manager.stop()


def fetch_many(blog_ids, settings):
    """
    여러 블로그를 순회하며 통계를 수집한다. 요청 간 랜덤 딜레이를 둬서
    짧은 시간에 대량 순회하지 않도록 한다 (IP 차단 방지).
    """
    results = {}
    min_delay = settings.get("min_delay_seconds", 1.5)
    max_delay = settings.get("max_delay_seconds", 3.0)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=settings.get("headless", True))
        try:
            for i, blog_id in enumerate(blog_ids):
                results[blog_id] = fetch_blog_stats(blog_id, settings, browser=browser)
                if i < len(blog_ids) - 1:
                    time.sleep(random.uniform(min_delay, max_delay))
        finally:
            browser.close()

    return results
