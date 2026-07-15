"""
Phase 1: 카테고리별 인기 블로거 발굴.

1) config/categories.json의 seed_keywords로 네이버 오픈API 블로그 검색을 돌려서
   후보 블로거를 모으고, 여러 키워드에 걸쳐 반복 노출될수록 가중치를 준다.
2) exclude_keywords / 협찬 문구가 섞인 글은 후보에서 제외한다.
3) 후보들의 공개 방문자수/이웃수를 blog_stats_parser로 조회한다.
4) 정규화된 가중 점수로 정렬해 top_n을 뽑고 storage/rankings.db에 저장한다.

실행: python crawler/blog_discovery.py [카테고리명 ...]
      인자를 안 주면 config/categories.json에 있는 전체 카테고리를 순차 실행한다.
"""

import json
import os
import re
import sqlite3
import sys
import time
from datetime import date
from pathlib import Path

import requests
from dotenv import load_dotenv

sys.path.append(str(Path(__file__).resolve().parent))
from blog_stats_parser import fetch_many  # noqa: E402

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

CONFIG_DIR = BASE_DIR / "config"
DB_PATH = BASE_DIR / "storage" / "rankings.db"

TAG_RE = re.compile(r"<[^>]+>")
BLOG_ID_RE = re.compile(r"blog\.naver\.com/([^/?]+)")


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def strip_tags(text):
    return TAG_RE.sub("", text)


def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS blogger_rankings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT NOT NULL,
            collected_date TEXT NOT NULL,
            blog_id TEXT NOT NULL,
            blogger_name TEXT,
            blogger_link TEXT,
            exposure_count INTEGER,
            today_visitors INTEGER,
            total_visitors INTEGER,
            neighbor_count INTEGER,
            influence_score REAL,
            rank INTEGER,
            UNIQUE(category, collected_date, blog_id)
        )
        """
    )
    conn.commit()
    return conn


def search_naver_blog(keyword, settings, client_id, client_secret):
    headers = {
        "X-Naver-Client-Id": client_id,
        "X-Naver-Client-Secret": client_secret,
    }
    params = {
        "query": keyword,
        "display": settings.get("display_per_keyword", 100),
        "sort": settings.get("sort", "sim"),
    }
    resp = requests.get(settings["endpoint"], headers=headers, params=params, timeout=10)
    resp.raise_for_status()
    return resp.json().get("items", [])


def collect_candidates(category_cfg, api_settings, client_id, client_secret):
    """seed_keywords를 순회하며 블로거 후보를 모으고 노출 가중치를 계산한다."""
    candidates = {}  # blog_id -> {blogger_name, blogger_link, exposure_count}
    exclude_keywords = category_cfg.get("exclude_keywords", [])

    for keyword in category_cfg["seed_keywords"]:
        try:
            items = search_naver_blog(keyword, api_settings, client_id, client_secret)
        except requests.HTTPError as exc:
            print(f"[blog_discovery] '{keyword}' 검색 실패: {exc}")
            continue

        for item in items:
            title = strip_tags(item.get("title", ""))
            description = strip_tags(item.get("description", ""))
            combined_text = f"{title} {description}"

            if any(bad in combined_text for bad in exclude_keywords):
                continue

            blogger_link = item.get("bloggerlink", "")
            match = BLOG_ID_RE.search(blogger_link)
            blog_id = match.group(1) if match else blogger_link
            if not blog_id:
                continue

            entry = candidates.setdefault(
                blog_id,
                {
                    "blogger_name": item.get("bloggername", ""),
                    "blogger_link": blogger_link,
                    "exposure_count": 0,
                },
            )
            entry["exposure_count"] += 1

        time.sleep(api_settings.get("request_delay_seconds", 0.5))

    return candidates


def normalize(value, max_value):
    if not value or not max_value:
        return 0.0
    return value / max_value


def score_and_rank(candidates, stats_by_blog_id, weights, top_n):
    scored = []
    max_today = max((s["today_visitors"] or 0 for s in stats_by_blog_id.values() if s), default=0)
    max_total = max((s["total_visitors"] or 0 for s in stats_by_blog_id.values() if s), default=0)
    max_neighbor = max((s["neighbor_count"] or 0 for s in stats_by_blog_id.values() if s), default=0)
    max_exposure = max((c["exposure_count"] for c in candidates.values()), default=0)

    for blog_id, info in candidates.items():
        stats = stats_by_blog_id.get(blog_id)
        if stats is None:
            # 방문자/이웃 신호가 전혀 없는 블로그만 제외 (우회 금지).
            # 방문자수 위젯은 옵트인이라 없는 경우가 흔해서, 이웃수만 있어도
            # normalize()가 없는 필드는 0으로 처리하니 점수 계산에 포함시킨다.
            continue

        score = (
            normalize(stats["today_visitors"], max_today) * weights["today_visitors"]
            + normalize(stats["total_visitors"], max_total) * weights["total_visitors"]
            + normalize(stats["neighbor_count"], max_neighbor) * weights["neighbor_count"]
            + normalize(info["exposure_count"], max_exposure) * weights["exposure_count"]
        )

        scored.append(
            {
                "blog_id": blog_id,
                "blogger_name": info["blogger_name"],
                "blogger_link": info["blogger_link"],
                "exposure_count": info["exposure_count"],
                "today_visitors": stats["today_visitors"],
                "total_visitors": stats["total_visitors"],
                "neighbor_count": stats["neighbor_count"],
                "influence_score": round(score, 6),
            }
        )

    scored.sort(key=lambda x: x["influence_score"], reverse=True)
    return scored[:top_n]


def save_rankings(conn, category, ranked):
    today_str = date.today().isoformat()
    for rank, entry in enumerate(ranked, start=1):
        conn.execute(
            """
            INSERT OR REPLACE INTO blogger_rankings
            (category, collected_date, blog_id, blogger_name, blogger_link,
             exposure_count, today_visitors, total_visitors, neighbor_count,
             influence_score, rank)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                category,
                today_str,
                entry["blog_id"],
                entry["blogger_name"],
                entry["blogger_link"],
                entry["exposure_count"],
                entry["today_visitors"],
                entry["total_visitors"],
                entry["neighbor_count"],
                entry["influence_score"],
                rank,
            ),
        )
    conn.commit()


def run_category(category, categories_cfg, settings, client_id, client_secret, conn):
    category_cfg = categories_cfg[category]
    print(f"[blog_discovery] '{category}' 후보 수집 중...")
    candidates = collect_candidates(category_cfg, settings["naver_api"], client_id, client_secret)
    print(f"[blog_discovery] '{category}' 후보 {len(candidates)}명 발견")

    if not candidates:
        return []

    top_n = category_cfg.get("top_n", 20)
    multiplier = settings["blog_stats_crawl"].get("candidate_multiplier", 2)
    ranked_by_exposure = sorted(
        candidates.items(), key=lambda kv: kv[1]["exposure_count"], reverse=True
    )
    stats_targets = [blog_id for blog_id, _ in ranked_by_exposure[: top_n * multiplier]]

    print(f"[blog_discovery] '{category}' 방문자 통계 조회 대상 {len(stats_targets)}명")
    stats_by_blog_id = fetch_many(stats_targets, settings["blog_stats_crawl"])

    ranked = score_and_rank(candidates, stats_by_blog_id, settings["scoring_weights"], top_n)
    save_rankings(conn, category, ranked)
    print(f"[blog_discovery] '{category}' 랭킹 저장 완료 ({len(ranked)}명)")
    return ranked


def main():
    client_id = os.environ.get("NAVER_CLIENT_ID")
    client_secret = os.environ.get("NAVER_CLIENT_SECRET")
    if not client_id or not client_secret:
        print(
            "[blog_discovery] NAVER_CLIENT_ID / NAVER_CLIENT_SECRET이 설정되지 않았습니다. "
            f".env 파일에 값을 채워주세요 ({BASE_DIR / '.env'})"
        )
        sys.exit(1)

    categories_cfg = load_json(CONFIG_DIR / "categories.json")
    settings = load_json(CONFIG_DIR / "settings.json")

    requested = sys.argv[1:] or list(categories_cfg.keys())
    conn = init_db()

    try:
        for category in requested:
            if category not in categories_cfg:
                print(f"[blog_discovery] 알 수 없는 카테고리: {category}")
                continue
            run_category(category, categories_cfg, settings, client_id, client_secret, conn)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
