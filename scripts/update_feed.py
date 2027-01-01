#!/usr/bin/env python3
"""삼호교회 2027 — 최신 삼호교회TV 영상 · 삼호성경퀴즈 게시물 갱신 스크립트.

GitHub Actions(.github/workflows/update-feed.yml)에서 매시간 실행되어
  1) 삼호교회TV 유튜브 RSS(videos.xml)에서 가장 최신이면서 실제로 재생되는 영상과
     다음 후보(최대 8개)를 골라 내고,
  2) 삼호성경퀴즈(@SamhoBibleQuiz) 채널의 '게시물' 탭을 읽어 가장 최근 게시물(퀴즈)을
     고른 뒤,
`latest.json`(그리고 TV 최신 영상 썸네일 `yt-latest.jpg`)을 갱신한다.

유튜브 커뮤니티 게시물은 videos.xml(RSS)에 나오지 않고, 브라우저에서 직접 부르면
CORS에 막히므로, 저장소 안의 정적 파일 latest.json으로 만들어 GitHub Pages와
피클 미니앱 백엔드(app.py)가 읽게 한다.

실행: python3 scripts/update_feed.py
"""
import datetime
import json
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parent.parent
LATEST_PATH = ROOT / "latest.json"
THUMB_PATH = ROOT / "yt-latest.jpg"

TV_CHANNEL_ID = "UCylciDvxuVADcakL9boEsXg"
QUIZ_CHANNEL_HANDLE = "@SamhoBibleQuiz"
QUIZ_POSTS_URL = "https://www.youtube.com/%s/posts" % QUIZ_CHANNEL_HANDLE
TV_RSS_URL = "https://www.youtube.com/feeds/videos.xml?channel_id=%s" % TV_CHANNEL_ID
# 채널 검색을 '라이브만' 필터(sp=EgJAAQ)로 열면 지금 방송 중인 스트림만 결과에 남는다(없으면 빈 목록)
TV_LIVE_SEARCH_URL = ("https://www.youtube.com/channel/%s/search?query=&sp=EgJAAQ%%253D%%253D" % TV_CHANNEL_ID)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
MAX_CANDS = 8         # 앱이 임베드 재생 실패 시 넘겨 볼 후보 수
MAX_TV_CHECK = 14     # oembed로 재생 가능 여부를 살펴볼 RSS 항목 수 (위에서부터)

NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
}


CHECK_MODE = False


def log(msg):
    """--check(조건 확인) 때는 stdout을 관찰 결과(JSON)로만 쓰므로 진행 로그는 stderr로 보낸다."""
    print(msg, file=sys.stderr if CHECK_MODE else sys.stdout, flush=True)


def http_get(url, timeout=20, accept_language="ko-KR,ko;q=0.9,en;q=0.6"):
    last_err = None
    for attempt in range(3):
        req = urllib.request.Request(url, headers={
            "User-Agent": UA,
            "Accept-Language": accept_language,
            "Cache-Control": "no-cache",
        })
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            raise
        except urllib.error.URLError as e:
            last_err = e
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            raise
    raise last_err


def parse_iso(s):
    if not s:
        return None
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def utc_iso(dt):
    if dt is None:
        return ""
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


# ── 1. 삼호교회TV 최신 영상 ──────────────────────────────────────────────
def oembed_ok(video_id):
    """oembed로 공개·재생 가능한 '일반 영상'인지 확인한다.

    - 401/403/404 → 비공개·삭제·임베드 불가 → 건너뜀
    - 응답에 title·thumbnail_url이 없으면 방금 올라온 라이브/프리미어 예약 영상
      (오프라인 빈 스트림)이라 재생이 안 되므로 건너뜀
    """
    url = "https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(
        "https://www.youtube.com/watch?v=" + video_id, safe="")
    try:
        data = json.loads(http_get(url, timeout=15).decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        log("  · oembed %s → HTTP %s (건너뜀)" % (video_id, e.code))
        return False
    except Exception as e:
        log("  · oembed %s → 오류 %s (건너뜀)" % (video_id, e))
        return False
    if not data.get("title") or not data.get("thumbnail_url"):
        log("  · oembed %s → 라이브/예약 영상으로 보임 (건너뜀)" % video_id)
        return False
    return True


def video_text(v):
    t = v.get("title") or {}
    runs = t.get("runs")
    if runs:
        return "".join(r.get("text", "") for r in runs).strip()
    return (t.get("simpleText") or "").strip()


def video_is_live(v):
    """검색 결과의 영상 항목이 '지금 방송 중(라이브)'인지 — 라이브 배지가 붙어 있다."""
    if isinstance(v.get("liveData"), dict) and v.get("liveData"):
        return True
    for ov in (v.get("thumbnailOverlays") or []):
        st = (ov or {}).get("thumbnailOverlayTimeStatusRenderer") or {}
        if str(st.get("style") or "").upper() == "LIVE":
            return True
    for b in (v.get("badges") or []):
        mb = (b or {}).get("metadataBadgeRenderer") or {}
        if "LIVE" in str(mb.get("style") or "").upper():
            return True
    return False


def fetch_live_now():
    """삼호교회TV가 지금 생방송(라이브) 중이면 {id,title,link}, 아니면 None.

    유튜브 채널 검색을 '라이브만' 필터로 열어 방송 중인 스트림만 추린다.
    페이지를 읽지 못하면 None(라이브 없음)이 아니라 오류를 올려, 부른 쪽이 기록하게 한다.
    """
    html = http_get(TV_LIVE_SEARCH_URL, timeout=25).decode("utf-8", "replace")
    data = extract_yt_initial_data(html)
    if data is None:
        raise RuntimeError("삼호교회TV 라이브 검색 페이지에서 ytInitialData를 찾지 못했습니다.")
    for v in iter_named(data, "videoRenderer"):
        if not isinstance(v, dict):
            continue
        vid = (v.get("videoId") or "").strip()
        if not vid or not video_is_live(v):
            continue
        return {"id": vid, "title": video_text(v) or "삼호교회TV 라이브",
                "link": "https://www.youtube.com/watch?v=" + vid}
    return None


def fetch_tv_entries_from_tabs():
    """RSS가 일시 503 등 오류를 낼 때 채널 /streams·/videos 탭에서 최신 항목을 읽는다."""
    age_units = {
        "초": 1 / 3600, "분": 1 / 60, "시간": 1, "일": 24,
        "주": 24 * 7, "개월": 24 * 30, "년": 24 * 365,
    }

    def parse_age_hours(parts):
        joined = " ".join(parts or [])
        m = re.search(r"(\d+)\s*(초|분|시간|일|주|개월|년)\s*전", joined)
        if not m:
            return 10**9
        return int(m.group(1)) * age_units[m.group(2)]

    items = []
    seen = set()
    for tab_idx, tab in enumerate(("streams", "videos")):
        url = "https://www.youtube.com/channel/%s/%s" % (TV_CHANNEL_ID, tab)
        html = http_get(url, timeout=20, accept_language="ko-KR,ko;q=0.9").decode("utf-8", "replace")
        data = extract_yt_initial_data(html)
        if data is None:
            continue
        for pos, lv in enumerate(iter_named(data, "lockupViewModel")):
            if not isinstance(lv, dict) or pos >= 12:
                continue
            vid = (lv.get("contentId") or "").strip()
            if not vid or vid in seen:
                continue
            meta = (lv.get("metadata") or {}).get("lockupMetadataViewModel") or {}
            title = ((meta.get("title") or {}).get("content") or "").strip()
            rows = ((meta.get("metadata") or {}).get("contentMetadataViewModel") or {}).get("metadataRows") or []
            parts = []
            for r in rows:
                for p in (r.get("metadataParts") or []):
                    txt = ((p.get("text") or {}).get("content") or "").strip()
                    if txt:
                        parts.append(txt)
            seen.add(vid)
            items.append({
                "idx": len(items),
                "tab_idx": tab_idx,
                "pos": pos,
                "age": parse_age_hours(parts),
                "id": vid,
                "title": title,
                "link": "https://www.youtube.com/watch?v=" + vid,
                "published": None,
            })
    if not items:
        raise RuntimeError("삼호교회TV 채널 탭(/streams·/videos)에서 영상을 찾지 못했습니다.")
    items.sort(key=lambda x: (x["age"], x["tab_idx"], x["pos"]))
    return items


def fetch_tv_feed():
    # 라이브가 있으면 라이브가 1순위, 없으면 최신 영상순(발행 시각 내림차순).
    live = None
    try:
        live = fetch_live_now()
        if live:
            log("  → 라이브 방송 중: %s | %s" % (live["id"], live["title"]))
        else:
            log("  · 지금 라이브 방송 없음 — 최신 영상순")
    except Exception as e:
        log("  · 라이브 확인 실패(최신 영상으로 계속): %s" % e)

    try:
        raw = http_get(TV_RSS_URL, timeout=20, accept_language="ko-KR,ko;q=0.9")
        root = ET.fromstring(raw)
        entries = []
        for idx, e in enumerate(root.findall("a:entry", NS)):
            vid = e.findtext("yt:videoId", default="", namespaces=NS).strip()
            title = e.findtext("a:title", default="", namespaces=NS).strip()
            link = ""
            for le in e.findall("a:link", NS):
                if le.get("rel") == "alternate" and le.get("href"):
                    link = le.get("href")
                    break
            if not link and vid:
                link = "https://www.youtube.com/watch?v=" + vid
            pub = parse_iso(e.findtext("a:published", default="", namespaces=NS))
            entries.append({"idx": idx, "id": vid, "title": title, "link": link, "published": pub})
        entries = [x for x in entries if x["id"]]
        # 최신순: 발행 시각 내림차순 (같으면 RSS 순서)
        entries.sort(key=lambda x: (-(x["published"].timestamp() if x["published"] else 0), x["idx"]))
    except Exception as rss_err:
        log("  · RSS 조회 실패(%s) — 채널 탭으로 대체 조회" % rss_err)
        entries = fetch_tv_entries_from_tabs()

    cands = []
    checked = 0
    for e in entries:
        if len(cands) >= MAX_CANDS or checked >= MAX_TV_CHECK:
            break
        checked += 1
        if not oembed_ok(e["id"]):
            continue
        cands.append({
            "id": e["id"],
            "title": e["title"],
            "link": e["link"],
            "published": utc_iso(e["published"]),
        })
    if not cands and not live:
        raise RuntimeError("삼호교회TV RSS에서 재생 가능한 영상을 찾지 못했습니다.")

    ordered = []
    if live:
        ordered.append({"id": live["id"], "title": live["title"], "link": live["link"], "live": True})
    for c in cands:
        if live and c["id"] == live["id"]:
            continue
        ordered.append(c)
    top = ordered[0]
    tv = {
        "id": top["id"],
        "title": top["title"],
        "link": top["link"],
        "published": utc_iso(datetime.datetime.now(datetime.timezone.utc)) if live else top["published"],
        "thumbnail": "https://i.ytimg.com/vi/%s/hqdefault.jpg" % top["id"],
        "live": bool(live),
        "candidates": [],
    }
    for c in ordered:
        item = {"id": c["id"], "title": c["title"], "link": c["link"]}
        if c.get("live"):
            item["live"] = True
        tv["candidates"].append(item)
    return tv


def update_thumb(video_id):
    """최신 영상 썸네일을 yt-latest.jpg 로 내려받는다(바뀐 경우에만 기록)."""
    url = "https://i.ytimg.com/vi/%s/hqdefault.jpg" % video_id
    try:
        data = http_get(url, timeout=20, accept_language="*")
    except Exception as e:
        log("  · 썸네일 내려받기 실패: %s" % e)
        return
    if len(data) < 500:
        log("  · 썸네일이 너무 작음 (%d bytes) — 건너뜀" % len(data))
        return
    old = THUMB_PATH.read_bytes() if THUMB_PATH.exists() else b""
    if old == data:
        log("  · yt-latest.jpg 변경 없음")
        return
    THUMB_PATH.write_bytes(data)
    log("  · yt-latest.jpg 갱신 (%d bytes)" % len(data))


# ── 2. 삼호성경퀴즈 최신 게시물 ──────────────────────────────────────────
def iter_named(obj, name):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == name:
                yield v
            else:
                yield from iter_named(v, name)
    elif isinstance(obj, list):
        for v in obj:
            yield from iter_named(v, name)


def extract_yt_initial_data(html):
    for pat in (r"var ytInitialData\s*=\s*(\{.*?\});\s*</script>",
                r'ytInitialData"\s*\]\s*=\s*(\{.*?\});'):
        m = re.search(pat, html, re.S)
        if m:
            try:
                return json.loads(m.group(1))
            except Exception:
                continue
    return None


def post_text(p):
    ct = p.get("contentText") or {}
    runs = ct.get("runs")
    if runs:
        return "".join(r.get("text", "") for r in runs).strip()
    return (ct.get("simpleText") or "").strip()


def node_text(node):
    """유튜브 텍스트 노드({runs:[{text}...]} 또는 {simpleText}) → 문자열."""
    if not isinstance(node, dict):
        return ""
    runs = node.get("runs")
    if runs:
        return "".join((r or {}).get("text", "") for r in runs if isinstance(r, dict)).strip()
    return (node.get("simpleText") or "").strip()


def quiz_detail(p):
    """backstagePostRenderer → 앱 자체 퀴즈 창에 쓸 상세 {question, choices, answer_index?, explanation?}.

    삼호성경퀴즈 게시물의 backstageAttachment.quizRenderer(공개 HTML)에
      - choices[i].text            → 보기 문장
      - choices[i].isCorrect       → 정답 여부(정답이 정확히 하나일 때만 answer_index 저장)
      - choices[i].explanation     → 해설 한 줄(정답/설명/성경 구절)
    이 들어 있다. 퀴즈가 아니거나 보기가 없으면 None.
    """
    att = p.get("backstageAttachment") or {}
    qr = att.get("quizRenderer")
    if not isinstance(qr, dict):
        return None
    choices = []
    correct = []
    explanations = []
    for c in (qr.get("choices") or []):
        if not isinstance(c, dict):
            continue
        txt = node_text(c.get("text"))
        if not txt:
            continue
        ex = node_text(c.get("explanation"))
        if c.get("isCorrect") is True:
            correct.append(len(choices))
        if ex:
            explanations.append((len(choices), ex))
        choices.append(txt)
    if not choices:
        return None
    detail = {"question": post_text(p), "choices": choices}
    if len(correct) == 1:
        detail["answer_index"] = correct[0]
    if explanations:
        # 보기마다 같은 해설이 붙으므로 정답 보기의 해설을 우선 쓴다
        ex = ""
        if len(correct) == 1:
            ex = dict(explanations).get(correct[0], "")
        detail["explanation"] = ex or explanations[0][1]
    return detail


def post_published_abs(post_id):
    """게시물 상세 페이지의 publishDate(절대 시각)를 읽는다."""
    url = "https://www.youtube.com/post/" + post_id
    try:
        html = http_get(url, timeout=20).decode("utf-8", "replace")
    except Exception as e:
        log("  · 게시물 %s 상세 조회 실패: %s" % (post_id, e))
        return None
    for key in ("publishDate", "datePublished"):
        m = re.search(r'"%s"\s*:\s*"([^"]+)"' % key, html)
        if m:
            return parse_iso(m.group(1))
    return None


def fetch_quiz_feed():
    html = http_get(QUIZ_POSTS_URL, timeout=25).decode("utf-8", "replace")
    data = extract_yt_initial_data(html)
    if data is None:
        raise RuntimeError("삼호성경퀴즈 게시물 페이지에서 ytInitialData를 찾지 못했습니다.")

    posts = []
    seen = set()
    for p in iter_named(data, "backstagePostRenderer"):
        if not isinstance(p, dict):
            continue
        pid = (p.get("postId") or "").strip()
        if not pid or pid in seen:
            continue
        seen.add(pid)
        att = p.get("backstageAttachment") or {}
        posts.append({
            "order": len(posts),
            "id": pid,
            "text": post_text(p),
            "attachment": next(iter(att.keys()), ""),
            "published_rel": (p.get("publishedTimeText") or {}).get("runs", [{}])[0].get("text", ""),
            "detail": quiz_detail(p),
        })
    if not posts:
        raise RuntimeError("삼호성경퀴즈 게시물을 찾지 못했습니다.")

    log("  · 게시물 %d개 (페이지 순서대로):" % len(posts))
    for p in posts:
        log("      - %s [%s] %s | %s" % (p["id"], p["attachment"] or "-", p["published_rel"], p["text"][:50]))

    # 페이지 맨 위 몇 개의 절대 발행 시각을 확인해 가장 최근 것을 고른다
    # (고정 게시물이 맨 위에 있어도 정확히 고르기 위함). 절대 시각을 못 읽으면 페이지 첫 항목.
    best = posts[0]
    got_abs = False
    for p in posts[:5]:
        dt = post_published_abs(p["id"])
        if dt is not None:
            p["published_dt"] = dt
            got_abs = True
    if got_abs:
        dated = [p for p in posts[:5] if p.get("published_dt") is not None]
        best = max(dated, key=lambda p: (p["published_dt"], -p["order"]))
    title = best["text"] or "삼호성경퀴즈 새 게시물"
    quiz = {
        "id": best["id"],
        "title": title,
        "link": "https://www.youtube.com/post/" + best["id"],
        "published": utc_iso(best.get("published_dt")),
    }
    # 앱 안 자체 퀴즈 창용 상세(보기·정답·해설) — 공개 quizRenderer에서 읽은 것만 담는다.
    # 없으면(구버전 게시물·이미지 게시물) 예전 네 필드만 남아 앱이 '유튜브에서 보기'로 대체한다.
    detail = best.get("detail")
    if detail:
        quiz["question"] = detail.get("question") or title
        quiz["choices"] = detail["choices"]
        if "answer_index" in detail:
            quiz["answer_index"] = detail["answer_index"]
        if detail.get("explanation"):
            quiz["explanation"] = detail["explanation"]
    return quiz


def main():
    old = load_json(LATEST_PATH) or {}
    old_tv = old.get("tv") if isinstance(old, dict) else None
    old_quiz = old.get("quiz") if isinstance(old, dict) else None

    tv = None
    quiz = None
    tv_err = quiz_err = None

    log("· 삼호교회TV RSS 조회")
    try:
        tv = fetch_tv_feed()
        log("  → 최신 영상: %s | %s" % (tv["id"], tv["title"]))
        log("  → 후보 %d개" % len(tv["candidates"]))
    except Exception as e:
        tv_err = e
        log("  ✗ 실패: %s" % e)

    log("· 삼호성경퀴즈 게시물 조회")
    try:
        quiz = fetch_quiz_feed()
        log("  → 최신 퀴즈: %s | %s" % (quiz["id"], quiz["title"]))
    except Exception as e:
        quiz_err = e
        log("  ✗ 실패: %s" % e)

    if tv is None and old_tv:
        log("  (이전 latest.json의 tv를 유지합니다)")
        tv = old_tv
    if quiz is None and old_quiz:
        log("  (이전 latest.json의 quiz를 유지합니다)")
        quiz = old_quiz
    if tv is None or quiz is None:
        log("✗ 최신 피드를 만들 수 없습니다 (tv=%s, quiz=%s)" % (tv_err, quiz_err))
        return 1

    if old.get("tv") == tv and old.get("quiz") == quiz and old.get("updated_at"):
        log("• latest.json 변경 없음")
    else:
        feed = {
            "updated_at": utc_iso(datetime.datetime.now(datetime.timezone.utc)),
            "tv": tv,
            "quiz": quiz,
        }
        LATEST_PATH.write_text(json.dumps(feed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        log("• latest.json 갱신 (%s)" % feed["updated_at"])

    log("· 썸네일 확인")
    update_thumb(tv["id"])
    return 0


def check_main():
    """scheduled-action 의 check.sh 용 — 새 콘텐츠가 생겼을 때만 exit 0.

    0: latest.json 과 달라짐(실행을 연다, stdout에 새 콘텐츠 JSON)
    1: 달라진 것 없음(조용히 넘어감)
    2: 확인 실패(stderr에 이유)
    """
    global CHECK_MODE
    CHECK_MODE = True
    try:
        old = load_json(LATEST_PATH) or {}
        old_tv = old.get("tv") or {}
        old_quiz = old.get("quiz") or {}
        tv = fetch_tv_feed()
        quiz = fetch_quiz_feed()
    except Exception as e:
        print("check failed: %s" % e, file=sys.stderr)
        return 2
    changed = (
        tv.get("id") != old_tv.get("id")
        or tv.get("title") != old_tv.get("title")
        or bool(tv.get("live")) != bool(old_tv.get("live"))
        or quiz.get("id") != old_quiz.get("id")
        or quiz.get("title") != old_quiz.get("title")
    )
    if not changed:
        log("변화 없음 — tv=%s quiz=%s" % (tv.get("id"), quiz.get("id")))
        return 1
    facts = {
        "latest_json": str(LATEST_PATH),
        "tv": {"id": tv.get("id"), "title": tv.get("title"), "link": tv.get("link"), "live": bool(tv.get("live"))},
        "quiz": {"id": quiz.get("id"), "title": quiz.get("title"), "link": quiz.get("link")},
        "previous_tv": {"id": old_tv.get("id"), "title": old_tv.get("title"), "live": bool(old_tv.get("live"))},
        "previous_quiz": {"id": old_quiz.get("id"), "title": old_quiz.get("title")},
    }
    print(json.dumps(facts, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        sys.exit(check_main())
    sys.exit(main())
