"""Historical metric snapshots, viral velocity/breakout radar, and account monetization/schedule profiles."""
import json
import re
import time
from collections import Counter
from datetime import datetime, timezone, timedelta

import media_store

CN_TZ = timezone(timedelta(hours=8))
SNAPSHOT_MIN_INTERVAL = 1800  # 30 minutes if metrics unchanged
WEEKDAY_LABELS = ('周一', '周二', '周三', '周四', '周五', '周六', '周日')
TIME_SLOTS = (
    ('00-06 凌晨', range(0, 6)),
    ('06-11 早间', range(6, 11)),
    ('11-14 午间', range(11, 14)),
    ('14-18 下午', range(14, 18)),
    ('18-21 晚高峰', range(18, 21)),
    ('21-24 夜间', range(21, 24)),
)


def _int(val) -> int:
    try:
        return max(0, int(val or 0))
    except (TypeError, ValueError):
        return 0


def _median(nums: list[int | float]) -> float:
    cleaned = sorted(float(x) for x in nums if x is not None)
    if not cleaned:
        return 0.0
    n = len(cleaned)
    mid = n // 2
    if n % 2 == 1:
        return cleaned[mid]
    return (cleaned[mid - 1] + cleaned[mid]) / 2.0


def record_snapshots(db, account_id: str, items: list[dict], now_ts: int | None = None) -> int:
    """Persist metric snapshots for refreshed/ingested works with change/time throttling."""
    if not account_id or not items:
        return 0
    ts = int(now_ts if now_ts is not None else time.time())
    work_ids = [str(it.get('id') or '').strip() for it in items if it.get('id')]
    if not work_ids:
        return 0

    placeholders = ','.join('?' for _ in work_ids)
    latest = {}
    for row in db.execute(
        f"""SELECT s.work_id, s.captured_at, s.likes, s.collects, s.comments, s.shares
            FROM work_snapshots s
            JOIN (
                SELECT work_id, MAX(captured_at) AS max_ts
                FROM work_snapshots
                WHERE account_id=? AND work_id IN ({placeholders})
                GROUP BY work_id
            ) m ON m.work_id = s.work_id AND m.max_ts = s.captured_at
            WHERE s.account_id=?""",
        (account_id, *work_ids, account_id),
    ).fetchall():
        latest[row['work_id']] = (
            int(row['captured_at']), _int(row['likes']), _int(row['collects']),
            _int(row['comments']), _int(row['shares']),
        )

    inserts = []
    for it in items:
        wid = str(it.get('id') or '').strip()
        if not wid:
            continue
        likes = _int(it.get('likes'))
        collects = _int(it.get('collects'))
        comments = _int(it.get('comments'))
        shares = _int(it.get('shares'))
        prev = latest.get(wid)
        if prev:
            prev_ts, p_l, p_c, p_m, p_s = prev
            changed = (likes, collects, comments, shares) != (p_l, p_c, p_m, p_s)
            if prev_ts == ts:
                continue
            if not changed and (ts - prev_ts) < SNAPSHOT_MIN_INTERVAL:
                continue
        inserts.append((account_id, wid, ts, likes, collects, comments, shares))

    if inserts:
        db.executemany(
            """INSERT OR REPLACE INTO work_snapshots
               (account_id, work_id, captured_at, likes, collects, comments, shares)
               VALUES (?,?,?,?,?,?,?)""",
            inserts,
        )
    return len(inserts)


def seed_initial_snapshots(db, account_id: str = '', now_ts: int | None = None) -> int:
    """Create baseline snapshots for works that have never been snapshotted yet."""
    ts = int(now_ts if now_ts is not None else time.time())
    where = 'WHERE w.account_id=?' if account_id else ''
    params = (account_id,) if account_id else ()
    rows = db.execute(
        f"""SELECT w.account_id, w.id, w.likes, w.collects, w.comments, w.shares
            FROM works w
            LEFT JOIN work_snapshots s ON s.account_id=w.account_id AND s.work_id=w.id
            {where} {"AND" if where else "WHERE"} s.work_id IS NULL""",
        params,
    ).fetchall()
    if not rows:
        return 0
    db.executemany(
        """INSERT OR IGNORE INTO work_snapshots
           (account_id, work_id, captured_at, likes, collects, comments, shares)
           VALUES (?,?,?,?,?,?,?)""",
        [
            (r['account_id'], r['id'], ts, _int(r['likes']), _int(r['collects']), _int(r['comments']), _int(r['shares']))
            for r in rows
        ],
    )
    return len(rows)


def account_medians(db, account_ids: list[str] | set[str], sample_limit: int = 40) -> dict[str, float]:
    """Compute recent median likes per account (robust baseline for breakout ratio)."""
    out: dict[str, float] = {}
    for aid in set(account_ids or []):
        rows = db.execute(
            """SELECT likes FROM works
               WHERE account_id=? AND position < 1000000 AND likes IS NOT NULL
               ORDER BY published DESC, position ASC
               LIMIT ?""",
            (aid, sample_limit),
        ).fetchall()
        vals = [_int(r['likes']) for r in rows]
        out[aid] = _median(vals) if vals else 0.0
    return out


def compute_interaction_ratios(likes: int, collects: int, comments: int, shares: int) -> dict:
    base = max(_int(likes), 1)
    l_val = _int(likes)
    if l_val <= 0:
        return {'collect_ratio': 0.0, 'share_ratio': 0.0, 'comment_ratio': 0.0}
    return {
        'collect_ratio': round(_int(collects) / base, 3),
        'share_ratio': round(_int(shares) / base, 3),
        'comment_ratio': round(_int(comments) / base, 3),
    }


def _baseline_snapshot(snaps: list[tuple[int, int, int, int, int]], cutoff_ts: int):
    """Pick the snapshot closest to cutoff_ts (preferring oldest >= cutoff, else latest <= cutoff)."""
    if not snaps:
        return None
    # snaps sorted ascending by captured_at
    after = [s for s in snaps if s[0] >= cutoff_ts]
    before = [s for s in snaps if s[0] < cutoff_ts]
    if before:
        return before[-1]
    return after[0] if after else snaps[0]


def work_signals_map(db, works: list[dict], now_ts: int | None = None) -> dict[tuple[str, str], dict]:
    """Compute velocity, breakout multiplier, and interaction ratios for a batch of works."""
    if not works:
        return {}
    ts = int(now_ts if now_ts is not None else time.time())
    aids = list({str(w.get('account_id') or '') for w in works if w.get('account_id')})
    medians = account_medians(db, aids)

    snaps_by_key: dict[tuple[str, str], list[tuple[int, int, int, int, int]]] = {}
    by_acc: dict[str, list[str]] = {}
    for w in works:
        aid = str(w.get('account_id') or '')
        wid = str(w.get('id') or '')
        if aid and wid:
            by_acc.setdefault(aid, []).append(wid)

    for aid, wids in by_acc.items():
        placeholders = ','.join('?' for _ in wids)
        for row in db.execute(
            f"""SELECT work_id, captured_at, likes, collects, comments, shares
                FROM work_snapshots
                WHERE account_id=? AND work_id IN ({placeholders})
                ORDER BY captured_at ASC""",
            (aid, *wids),
        ).fetchall():
            snaps_by_key.setdefault((aid, row['work_id']), []).append((
                int(row['captured_at']), _int(row['likes']), _int(row['collects']),
                _int(row['comments']), _int(row['shares']),
            ))

    cutoff_24h = ts - 86400
    cutoff_7d = ts - 7 * 86400
    result: dict[tuple[str, str], dict] = {}
    for w in works:
        aid = str(w.get('account_id') or '')
        wid = str(w.get('id') or '')
        key = (aid, wid)
        likes = _int(w.get('likes'))
        collects = _int(w.get('collects'))
        comments = _int(w.get('comments'))
        shares = _int(w.get('shares'))
        published = _int(w.get('published'))
        med = medians.get(aid, 0.0)
        breakout_ratio = round(likes / max(med, 10.0), 2) if likes > 0 else 0.0

        snaps = snaps_by_key.get(key, [])
        delta_24h = 0
        delta_collects_24h = 0
        delta_shares_24h = 0
        delta_7d = 0
        likes_per_hour = 0.0
        span_hours_24h = 0.0
        span_hours_7d = 0.0
        if len(snaps) >= 2:
            base24 = _baseline_snapshot(snaps, cutoff_24h)
            base7 = _baseline_snapshot(snaps, cutoff_7d)
            if base24:
                delta_24h = max(0, likes - base24[1])
                delta_collects_24h = max(0, collects - base24[2])
                delta_shares_24h = max(0, shares - base24[4])
                span_hours_24h = round(max((ts - base24[0]) / 3600.0, 0.05), 1)
                hours = max((ts - base24[0]) / 3600.0, 0.25)
                likes_per_hour = round(delta_24h / hours, 1)
            if base7:
                delta_7d = max(0, likes - base7[1])
                span_hours_7d = round(max((ts - base7[0]) / 3600.0, 0.05), 1)
        elif published and 0 < (ts - published) <= 72 * 3600 and likes > 0:
            # New work published within 72h: estimate initial velocity since publish
            hours_since_pub = max((ts - published) / 3600.0, 1.0)
            span_hours_24h = round(hours_since_pub, 1)
            likes_per_hour = round(likes / hours_since_pub, 1)

        ratios = compute_interaction_ratios(likes, collects, comments, shares)
        age_days = (ts - published) / 86400.0 if published and ts >= published else 999.0
        is_breakout = likes >= 100 and breakout_ratio >= 2.5
        is_rising = delta_24h >= 30 or (age_days <= 3.0 and likes_per_hour >= 15.0) or (is_breakout and age_days <= 7.0)
        result[key] = {
            'account_median_likes': round(med, 1),
            'breakout_ratio': breakout_ratio,
            'delta_likes_24h': delta_24h,
            'delta_collects_24h': delta_collects_24h,
            'delta_shares_24h': delta_shares_24h,
            'delta_likes_7d': delta_7d,
            'span_hours_24h': span_hours_24h,
            'span_hours_7d': span_hours_7d,
            'likes_per_hour': likes_per_hour,
            'snapshot_count': len(snaps),
            'is_breakout': is_breakout,
            'is_rising': is_rising,
            **ratios,
        }
    return result


def _group_radar_by_category(items: list[dict], per_group: int = 8) -> list[dict]:
    """Group sorted radar works by account category while preserving top-item priority order."""
    buckets: dict[str, list[dict]] = {}
    for item in items:
        cat_name = str(item.get('account_category') or '').strip() or '未分类'
        buckets.setdefault(cat_name, []).append(item)
    return [
        {
            'category': cat_name,
            'total': len(g_items),
            'items': g_items[:per_group],
        }
        for cat_name, g_items in buckets.items()
    ]


def velocity_radar(db, window_hours: int = 24, platform: str = 'all', account_id: str = '',
                   category: str = '', min_likes: int = 0, limit: int = 40,
                   group_by_category: bool = False, now_ts: int | None = None) -> dict:
    """Return rising velocity ranking and breakout dark-horse ranking across the benchmark library."""
    ts = int(now_ts if now_ts is not None else time.time())
    window_hours = max(1, min(int(window_hours or 24), 24 * 30))
    limit = max(1, min(int(limit or 40), 100))
    cat_filter = str(category or '').strip()

    cat_clauses = []
    cat_params: list = []
    if platform in ('douyin', 'channels'):
        cat_clauses.append('platform=?')
        cat_params.append(platform)
    cat_where = ('WHERE ' + ' AND '.join(cat_clauses)) if cat_clauses else ''
    cat_rows = db.execute(
        f"""SELECT COALESCE(NULLIF(TRIM(category), ''), '未分类') AS cat, COUNT(*) AS cnt
            FROM accounts
            {cat_where}
            GROUP BY cat
            ORDER BY cnt DESC, cat ASC""",
        cat_params,
    ).fetchall()
    categories = [{'category': r['cat'], 'account_count': int(r['cnt'])} for r in cat_rows]

    clauses = ['w.position < 1000000']
    params: list = []
    if platform in ('douyin', 'channels'):
        clauses.append('a.platform=?')
        params.append(platform)
    if account_id:
        clauses.append('w.account_id=?')
        params.append(account_id)
    if cat_filter and cat_filter != 'all':
        clauses.append("COALESCE(NULLIF(TRIM(a.category), ''), '未分类')=?")
        params.append(cat_filter)
    if min_likes > 0:
        clauses.append('COALESCE(w.likes, 0) >= ?')
        params.append(int(min_likes))

    where = 'WHERE ' + ' AND '.join(clauses)
    # Candidate pool: recent 400 works by published + top 200 by likes + works with >=2 snapshots
    rows = db.execute(
        f"""SELECT w.account_id, w.id, w.title, w.url, w.cover, w.published,
                   w.likes, w.collects, w.comments, w.shares, w.note,
                   a.name AS account_name, a.platform AS account_platform, a.category AS account_category,
                   a.starred AS account_starred,
                   c.transcript, c.commerce_json, c.evidence_json, c.media_path
            FROM works w
            JOIN accounts a ON a.id = w.account_id
            LEFT JOIN work_content c ON c.account_id = w.account_id AND c.work_id = w.id
            {where}
            ORDER BY COALESCE(w.published, 0) DESC, COALESCE(w.likes, 0) DESC
            LIMIT 800""",
        params,
    ).fetchall()

    works = [dict(r) for r in rows]
    signals = work_signals_map(db, works, now_ts=ts)

    enriched = []
    for w in works:
        key = (w['account_id'], w['id'])
        sig = signals.get(key) or {}
        delta_window = sig.get('delta_likes_24h', 0) if window_hours <= 48 else sig.get('delta_likes_7d', 0)
        commerce = {}
        if w.get('commerce_json'):
            try:
                commerce = json.loads(w['commerce_json'])
            except (TypeError, ValueError):
                commerce = {}
        evidence = {}
        if w.get('evidence_json'):
            try:
                evidence = json.loads(w['evidence_json'])
            except (TypeError, ValueError):
                evidence = {}
        media_file = media_store.resolve_work_media(w['id'], w.get('media_path', ''), w['account_platform'])
        enriched.append({
            'id': w['id'],
            'account_id': w['account_id'],
            'account_name': w['account_name'],
            'account_platform': w['account_platform'],
            'account_category': (w['account_category'] or '').strip() or '未分类',
            'account_starred': bool(w['account_starred']),
            'title': w['title'] or '未命名作品',
            'url': w['url'] or '',
            'cover': w['cover'] or '',
            'published': _int(w['published']),
            'likes': _int(w['likes']),
            'collects': _int(w['collects']),
            'comments': _int(w['comments']),
            'shares': _int(w['shares']),
            'has_transcript': bool(w.get('transcript')),
            'has_media': bool(media_file),
            'commerce_status': commerce.get('status') or '',
            'commerce_product': commerce.get('product') or '',
            'hard_proof': bool(evidence.get('hard_proof')),
            'hard_proof_labels': evidence.get('labels') or [],
            'delta_window': delta_window,
            **sig,
        })

    rising_all = sorted(
        [x for x in enriched if x['delta_window'] > 0 or x['likes_per_hour'] >= 5.0 or x['is_rising']],
        key=lambda x: (x['delta_window'], x['likes_per_hour'], x['breakout_ratio'], x['likes']),
        reverse=True,
    )
    breakouts_all = sorted(
        [x for x in enriched if x['likes'] >= 50 and x['breakout_ratio'] >= 1.8],
        key=lambda x: (x['breakout_ratio'], x['likes'], x['share_ratio']),
        reverse=True,
    )
    rising = rising_all[:limit]
    breakouts = breakouts_all[:limit]
    per_group = max(5, min(limit, 10))
    rising_groups = _group_radar_by_category(rising_all, per_group=per_group) if group_by_category else []
    breakout_groups = _group_radar_by_category(breakouts_all, per_group=per_group) if group_by_category else []

    # Summary stats
    total_works = db.execute('SELECT COUNT(*) FROM works WHERE position < 1000000').fetchone()[0]
    unseeded_works = db.execute(
        """SELECT COUNT(*) FROM works w
           LEFT JOIN work_snapshots s ON s.account_id=w.account_id AND s.work_id=w.id
           WHERE w.position < 1000000 AND s.work_id IS NULL"""
    ).fetchone()[0]
    snap_total = db.execute('SELECT COUNT(*) FROM work_snapshots').fetchone()[0]
    tracked_works = db.execute('SELECT COUNT(DISTINCT account_id || ":" || work_id) FROM work_snapshots').fetchone()[0]
    multi_snap_works = db.execute(
        'SELECT COUNT(*) FROM (SELECT 1 FROM work_snapshots GROUP BY account_id, work_id HAVING COUNT(*) >= 2)'
    ).fetchone()[0]

    return {
        'window_hours': window_hours,
        'category': cat_filter if cat_filter and cat_filter != 'all' else '',
        'categories': categories,
        'group_by_category': bool(group_by_category),
        'total_works': total_works,
        'unseeded_works': unseeded_works,
        'snapshot_total': snap_total,
        'tracked_works': tracked_works,
        'multi_snapshot_works': multi_snap_works,
        'rising': rising,
        'breakouts': breakouts,
        'rising_groups': rising_groups,
        'breakout_groups': breakout_groups,
    }


def _extract_product_terms(product_str: str) -> list[str]:
    text = str(product_str or '').strip()
    if not text or text in ('无', '无明显带货', '无推广', '未知'):
        return []
    parts = [p.strip(' 《》「」【】()（）"\'') for p in re.split(r'[、,，/|+；;\n]+', text)]
    return [p for p in parts if 1 <= len(p) <= 24]


def account_profile(db, account_id: str, days: int = 30, now_ts: int | None = None) -> dict:
    """Build account-level monetization & publish schedule intelligence card."""
    ts = int(now_ts if now_ts is not None else time.time())
    days = max(7, min(int(days or 30), 365))
    cutoff = ts - days * 86400

    acc = db.execute(
        'SELECT id, platform, remote_id, name, category, avatar, refreshed, starred FROM accounts WHERE id=?',
        (account_id,),
    ).fetchone()
    if not acc:
        raise ValueError('账号不存在')

    rows = db.execute(
        """SELECT w.id, w.title, w.published, w.likes, w.collects, w.comments, w.shares,
                  c.transcript, c.commerce_json, c.evidence_json
           FROM works w
           LEFT JOIN work_content c ON c.account_id = w.account_id AND c.work_id = w.id
           WHERE w.account_id=? AND w.position < 1000000
           ORDER BY COALESCE(w.published, 0) DESC, w.position ASC""",
        (account_id,),
    ).fetchall()

    total_works = len(rows)
    recent_rows = [r for r in rows if _int(r['published']) >= cutoff]
    # If account hasn't published in last `days`, fall back to latest 30 works for cadence/schedule stats
    analysis_rows = recent_rows if len(recent_rows) >= 3 else rows[:30]
    scope_label = f'近 {days} 天' if len(recent_rows) >= 3 else f'最近 {len(analysis_rows)} 条'

    all_likes = [_int(r['likes']) for r in rows[:40]]
    median_likes = round(_median(all_likes), 1) if all_likes else 0.0
    avg_likes = round(sum(all_likes) / len(all_likes), 1) if all_likes else 0.0
    breakout_count = sum(1 for r in analysis_rows if _int(r['likes']) >= 100 and _int(r['likes']) >= max(median_likes, 10.0) * 2.5)
    breakout_rate = round(breakout_count / max(len(analysis_rows), 1) * 100, 1)

    c_ratios, s_ratios, m_ratios = [], [], []
    checked_count = 0
    suspected_count = 0
    hard_proof_count = 0
    pitch_styles = Counter()
    products = Counter()
    lead_channels = Counter()

    hours_hist = [0] * 24
    hour_likes: dict[int, list[int]] = {h: [] for h in range(24)}
    weekday_hist = [0] * 7
    pub_timestamps = []

    for r in analysis_rows:
        likes = _int(r['likes'])
        collects = _int(r['collects'])
        comments = _int(r['comments'])
        shares = _int(r['shares'])
        if likes > 0:
            c_ratios.append(collects / likes)
            s_ratios.append(shares / likes)
            m_ratios.append(comments / likes)

        pub = _int(r['published'])
        if pub > 1000000000:
            pub_timestamps.append(pub)
            dt = datetime.fromtimestamp(pub, tz=CN_TZ)
            hours_hist[dt.hour] += 1
            hour_likes[dt.hour].append(likes)
            weekday_hist[dt.weekday()] += 1

        commerce = {}
        if r['commerce_json']:
            try:
                commerce = json.loads(r['commerce_json'])
            except (TypeError, ValueError):
                commerce = {}
        evidence = {}
        if r['evidence_json']:
            try:
                evidence = json.loads(r['evidence_json'])
            except (TypeError, ValueError):
                evidence = {}

        has_hard = bool(evidence.get('hard_proof'))
        if has_hard:
            hard_proof_count += 1
            for lbl in (evidence.get('labels') or []):
                lead_channels[lbl] += 1
            for p_name in (evidence.get('products') or []):
                products[p_name] += 1

        c_status = commerce.get('status') or ''
        if c_status in ('suspected', 'no_signal', 'uncertain') or has_hard:
            checked_count += 1
        if c_status == 'suspected' or has_hard:
            suspected_count += 1
            reason = str(commerce.get('reason') or '')
            if has_hard:
                pitch_styles['挂车/挂载实锤'] += 1
            elif any(k in reason for k in ('左下角', '小黄车', '橱窗', '链接', '下单', '购买', '同款')):
                pitch_styles['直接口播挂车'] += 1
            else:
                pitch_styles['软植入/故事引流'] += 1
            for term in _extract_product_terms(commerce.get('product', '')):
                products[term] += 1
        elif c_status == 'no_signal':
            pitch_styles['纯内容无带货'] += 1

        for cue in (evidence.get('caption_cues') or []):
            lead_channels[cue] += 1

    commerce_rate = round(suspected_count / checked_count * 100, 1) if checked_count else 0.0
    if not checked_count:
        cadence_summary = '尚未完成带货识别，建议抽样分析近期作品'
    elif suspected_count == 0:
        cadence_summary = f'已核验 {checked_count} 条，暂未发现带货（偏纯内容涨粉/养号）'
    else:
        ratio_every = max(1, round(checked_count / suspected_count))
        if ratio_every == 1:
            cadence_summary = f'高频变现型：几乎每条均含带货/引流（{commerce_rate}%）'
        else:
            cadence_summary = f'养号穿插型：约每 {ratio_every} 条穿插 1 条带货（{commerce_rate}%）'

    # Publish interval
    pub_timestamps.sort(reverse=True)
    avg_interval_days = None
    if len(pub_timestamps) >= 2:
        span_days = (pub_timestamps[0] - pub_timestamps[-1]) / 86400.0
        avg_interval_days = round(max(span_days / (len(pub_timestamps) - 1), 0.1), 1)

    # Slot distribution and best performing slot
    slot_stats = []
    for label, hrs in TIME_SLOTS:
        cnt = sum(hours_hist[h] for h in hrs)
        slot_like_vals = [v for h in hrs for v in hour_likes[h]]
        slot_stats.append({
            'label': label,
            'count': cnt,
            'median_likes': round(_median(slot_like_vals), 1) if slot_like_vals else 0.0,
        })
    peak_slot = max(slot_stats, key=lambda s: s['count'])['label'] if any(s['count'] for s in slot_stats) else '暂无数据'
    best_slot_candidates = [s for s in slot_stats if s['count'] >= 2] or [s for s in slot_stats if s['count'] >= 1]
    best_perf_slot = max(best_slot_candidates, key=lambda s: s['median_likes'])['label'] if best_slot_candidates else '暂无数据'

    return {
        'account': dict(acc),
        'days': days,
        'scope_label': scope_label,
        'overview': {
            'total_works': total_works,
            'recent_works': len(recent_rows),
            'analyzed_sample': len(analysis_rows),
            'median_likes': median_likes,
            'avg_likes': avg_likes,
            'breakout_count': breakout_count,
            'breakout_rate': breakout_rate,
            'avg_collect_ratio': round(sum(c_ratios) / len(c_ratios), 3) if c_ratios else 0.0,
            'avg_share_ratio': round(sum(s_ratios) / len(s_ratios), 3) if s_ratios else 0.0,
            'avg_comment_ratio': round(sum(m_ratios) / len(m_ratios), 3) if m_ratios else 0.0,
        },
        'monetization': {
            'checked_count': checked_count,
            'suspected_count': suspected_count,
            'hard_proof_count': hard_proof_count,
            'commerce_rate': commerce_rate,
            'cadence_summary': cadence_summary,
            'pitch_styles': [{'label': k, 'count': v} for k, v in pitch_styles.most_common(6)],
            'top_products': [{'name': k, 'count': v} for k, v in products.most_common(10)],
            'lead_channels': [{'label': k, 'count': v} for k, v in lead_channels.most_common(6)],
        },
        'schedule': {
            'avg_interval_days': avg_interval_days,
            'peak_slot': peak_slot,
            'best_perf_slot': best_perf_slot,
            'hours': hours_hist,
            'slots': slot_stats,
            'weekdays': [
                {'label': WEEKDAY_LABELS[i], 'count': weekday_hist[i]}
                for i in range(7)
            ],
        },
    }


def top_hooks(db, platform: str = 'all', account_id: str = '', sort_by: str = 'likes', limit: int = 20) -> list[dict]:
    """Extract opening hooks (first ~100 chars of saved transcripts) paired with performance metrics."""
    limit = max(1, min(int(limit or 20), 60))
    clauses = ["TRIM(COALESCE(c.transcript, '')) <> ''", 'w.position < 1000000']
    params: list = []
    if platform in ('douyin', 'channels'):
        clauses.append('a.platform=?')
        params.append(platform)
    if account_id:
        clauses.append('w.account_id=?')
        params.append(account_id)
    rows = db.execute(
        f"""SELECT w.account_id, w.id, w.title, w.published, w.likes, w.collects, w.comments, w.shares,
                   a.name AS account_name, a.platform AS account_platform,
                   c.transcript, c.commerce_json
            FROM works w
            JOIN accounts a ON a.id = w.account_id
            JOIN work_content c ON c.account_id = w.account_id AND c.work_id = w.id
            WHERE {' AND '.join(clauses)}
            ORDER BY COALESCE(w.likes, 0) DESC
            LIMIT 300""",
        params,
    ).fetchall()

    items = []
    for r in rows:
        transcript = re.sub(r'\s+', ' ', (r['transcript'] or '').strip())
        hook = transcript[:110].rstrip()
        if len(transcript) > 110:
            hook += '…'
        likes = _int(r['likes'])
        collects = _int(r['collects'])
        comments = _int(r['comments'])
        shares = _int(r['shares'])
        ratios = compute_interaction_ratios(likes, collects, comments, shares)
        commerce_status = ''
        if r['commerce_json']:
            try:
                commerce_status = json.loads(r['commerce_json']).get('status') or ''
            except (TypeError, ValueError):
                pass
        items.append({
            'account_id': r['account_id'],
            'account_name': r['account_name'],
            'platform': r['account_platform'],
            'work_id': r['id'],
            'title': r['title'],
            'hook': hook,
            'published': _int(r['published']),
            'likes': likes,
            'collects': collects,
            'shares': shares,
            'commerce_status': commerce_status,
            **ratios,
        })

    if sort_by == 'collect_ratio':
        items.sort(key=lambda x: (x['likes'] >= 50, x['collect_ratio'], x['likes']), reverse=True)
    elif sort_by == 'share_ratio':
        items.sort(key=lambda x: (x['likes'] >= 50, x['share_ratio'], x['likes']), reverse=True)
    else:
        items.sort(key=lambda x: (x['likes'], x['shares']), reverse=True)
    return items[:limit]
