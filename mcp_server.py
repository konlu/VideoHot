#!/usr/bin/env python3
"""Built-in Model Context Protocol (MCP) stdio server for video-copy-analyzer.

Exposes the local benchmark SQLite + FTS5 transcript library, velocity/breakout radar,
account monetization & schedule profiles, WeChat Channels dark-horse search, sph/ ingest,
and scheduled radar status directly to AI Agents (Claude Code, Cursor, Codex, Antigravity, etc.).

Zero external MCP SDK required — speaks standard JSON-RPC 2.0 over stdio
(auto-detects both newline-delimited JSON and LSP Content-Length framing).
"""
import ctypes
import json
import os
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent
WEBAPP = ROOT / 'webapp'
if str(WEBAPP) not in sys.path:
    sys.path.insert(0, str(WEBAPP))

import accounts
import analytics
import channels_intel
import radar_scheduler
from commerce_ai import saved_review

SERVER_INFO = {
    'name': 'video-copy-analyzer',
    'version': '2.1.0',
}
PROTOCOL_VERSION = '2024-11-05'
SUPPORTED_PROTOCOL_VERSIONS = {'2024-11-05', '2025-03-26', '2025-06-18'}

TOOLS = [
    {
        'name': 'list_accounts',
        'description': '列出本地对标账号库，支持按平台（douyin/channels）、分类或星标筛选，返回作品数、已转写数和带货数。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'platform': {'type': 'string', 'enum': ['all', 'douyin', 'channels'], 'default': 'all'},
                'category': {'type': 'string', 'default': ''},
                'starred_only': {'type': 'boolean', 'default': False},
            },
        },
    },
    {
        'name': 'search_works',
        'description': '用 FTS5 全文检索本地对标库中的标题、口播逐字稿与分析结论，支持按点赞/收藏/转发/时间排序与带货筛选。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'query': {'type': 'string', 'default': '', 'description': '关键词，留空返回排行榜'},
                'account_id': {'type': 'string', 'default': ''},
                'platform': {'type': 'string', 'enum': ['all', 'douyin', 'channels'], 'default': 'all'},
                'commerce_only': {'type': 'boolean', 'default': False},
                'has_transcript_only': {'type': 'boolean', 'default': False},
                'sort': {'type': 'string', 'enum': ['likes', 'collects', 'comments', 'shares', 'published'], 'default': 'likes'},
                'limit': {'type': 'integer', 'default': 20, 'minimum': 1, 'maximum': 60},
            },
        },
    },
    {
        'name': 'get_work_detail',
        'description': '获取单条作品的完整口播逐字稿、AI 带货识别、真实挂车/挂载公众号证据、爆发倍数和历史数据快照。',
        'inputSchema': {
            'type': 'object',
            'required': ['account_id', 'work_id'],
            'properties': {
                'account_id': {'type': 'string'},
                'work_id': {'type': 'string'},
            },
        },
    },
    {
        'name': 'get_velocity_radar',
        'description': '获取「正在起量」增速雷达榜（24h/7d 点赞增量与每小时增速）和「爆发黑马」榜（相对账号中位点赞倍数）。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'window_hours': {'type': 'integer', 'default': 24, 'minimum': 1, 'maximum': 720},
                'platform': {'type': 'string', 'enum': ['all', 'douyin', 'channels'], 'default': 'all'},
                'account_id': {'type': 'string', 'default': ''},
                'category': {'type': 'string', 'default': ''},
                'min_likes': {'type': 'integer', 'default': 0},
                'limit': {'type': 'integer', 'default': 20, 'minimum': 1, 'maximum': 60},
                'group_by_category': {'type': 'boolean', 'default': False},
            },
        },
    },
    {
        'name': 'get_account_profile',
        'description': '获取单个对标账号的「变现与排期画像」：近 30 天带货率、推品词、变现节奏、发布间隔、黄金发布时段与爆发率。',
        'inputSchema': {
            'type': 'object',
            'required': ['account_id'],
            'properties': {
                'account_id': {'type': 'string'},
                'days': {'type': 'integer', 'default': 30, 'minimum': 7, 'maximum': 365},
            },
        },
    },
    {
        'name': 'get_top_hooks',
        'description': '提取已转写爆款作品的「黄金前 5 秒开头钩子」（逐字稿前 ~110 字），可按点赞、收藏率或转发率排序。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'platform': {'type': 'string', 'enum': ['all', 'douyin', 'channels'], 'default': 'all'},
                'account_id': {'type': 'string', 'default': ''},
                'sort_by': {'type': 'string', 'enum': ['likes', 'collect_ratio', 'share_ratio'], 'default': 'likes'},
                'limit': {'type': 'integer', 'default': 15, 'minimum': 1, 'maximum': 50},
            },
        },
    },
    {
        'name': 'search_channels_videos',
        'description': '调用本地微信视频号助手全网关键词搜索视频，自动计算黑马评分和互动结构比，发现小号爆大流量黑马。',
        'inputSchema': {
            'type': 'object',
            'required': ['keyword'],
            'properties': {
                'keyword': {'type': 'string'},
                'next_marker': {'type': 'string', 'default': ''},
            },
        },
    },
    {
        'name': 'ingest_sph_links',
        'description': '批量解析粘贴文本中的 weixin.qq.com/sph/ 视频号短链并写入本地对标库（可自动建号、记录快照与挂车证据）。',
        'inputSchema': {
            'type': 'object',
            'required': ['text'],
            'properties': {
                'text': {'type': 'string', 'description': '包含一条或多条 weixin.qq.com/sph/ 短链的文本'},
                'category': {'type': 'string', 'default': '手机随手收'},
                'enrich_profile': {'type': 'boolean', 'default': True},
            },
        },
    },
    {
        'name': 'get_radar_status',
        'description': '查看内置定时监控雷达的全局配置、监控目标列表和最近巡检记录。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'limit_runs': {'type': 'integer', 'default': 15, 'minimum': 1, 'maximum': 50},
            },
        },
    },
]

RESOURCES = [
    {
        'uri': 'vca://summary',
        'name': 'Benchmark Library Summary',
        'description': '本地对标库总览（账号数、作品数、已转写数、疑似带货数、快照数）',
        'mimeType': 'application/json',
    },
    {
        'uri': 'vca://radar/rising',
        'name': '24h Velocity & Breakout Radar',
        'description': '最近 24 小时正在起量与高爆发黑马作品 TOP 20',
        'mimeType': 'application/json',
    },
]

RESOURCE_TEMPLATES = [
    {
        'uriTemplate': 'vca://accounts/{account_id}/profile',
        'name': 'Account Monetization & Schedule Profile',
        'description': '按账号 ID 读取 30 天变现率、推品词、发布间隔与黄金发布时段画像',
        'mimeType': 'application/json',
    },
    {
        'uriTemplate': 'vca://accounts/{account_id}/works/{work_id}',
        'name': 'Work Detail & Transcript',
        'description': '按账号 ID 与作品 ID 读取完整口播逐字稿、AI 带货判断、挂车证据与历史快照',
        'mimeType': 'application/json',
    },
]


def _tool_list_accounts(args: dict) -> dict:
    platform = str(args.get('platform') or 'all')
    category = str(args.get('category') or '').strip()
    starred_only = bool(args.get('starred_only'))
    clauses = []
    params = []
    if platform in ('douyin', 'channels'):
        clauses.append('a.platform=?')
        params.append(platform)
    if category:
        clauses.append('a.category=?')
        params.append(category)
    if starred_only:
        clauses.append('COALESCE(a.starred,0)=1')
    where = ('WHERE ' + ' AND '.join(clauses)) if clauses else ''
    with accounts.connect() as db:
        rows = db.execute(
            f"""SELECT a.id, a.platform, a.remote_id, a.name, a.category, a.refreshed,
                       COALESCE(a.starred, 0) AS starred,
                       COUNT(w.id) AS work_count,
                       SUM(CASE WHEN TRIM(COALESCE(c.transcript,'')) <> '' THEN 1 ELSE 0 END) AS transcript_count,
                       SUM(CASE WHEN instr(COALESCE(c.commerce_json,''), '"suspected":true') > 0
                                 OR instr(COALESCE(c.evidence_json,''), '"hard_proof":true') > 0 THEN 1 ELSE 0 END) AS commerce_count
                FROM accounts a
                LEFT JOIN works w ON w.account_id=a.id AND w.position < 1000000
                LEFT JOIN work_content c ON c.account_id=w.account_id AND c.work_id=w.id
                {where}
                GROUP BY a.id
                ORDER BY COALESCE(a.starred,0) DESC, a.rowid ASC""",
            params,
        ).fetchall()
    return {'count': len(rows), 'accounts': [{**dict(r), 'starred': bool(r['starred'])} for r in rows]}


def _tool_search_works(args: dict) -> dict:
    query = str(args.get('query') or '').strip().lower()
    aid = str(args.get('account_id') or '').strip()
    platform = str(args.get('platform') or 'all')
    commerce_only = bool(args.get('commerce_only'))
    has_transcript_only = bool(args.get('has_transcript_only'))
    sort = str(args.get('sort') or 'likes')
    if sort not in ('likes', 'collects', 'comments', 'shares', 'published'):
        sort = 'likes'
    limit = max(1, min(int(args.get('limit') or 20), 60))

    clauses = ['w.position < 1000000']
    params = []
    if aid:
        clauses.append('w.account_id=?')
        params.append(aid)
    if platform in ('douyin', 'channels'):
        clauses.append('a.platform=?')
        params.append(platform)
    if has_transcript_only:
        clauses.append("TRIM(COALESCE(c.transcript,'')) <> ''")
    if commerce_only:
        clauses.append("(instr(COALESCE(c.commerce_json,''), '\"suspected\":true') > 0 OR instr(COALESCE(c.evidence_json,''), '\"hard_proof\":true') > 0)")
    if query:
        clauses.append("""instr(vca_fold(coalesce(w.title,'') || char(10) ||
            coalesce(c.transcript,'') || char(10) || coalesce(c.analysis,'')), ?) > 0""")
        params.append(query)

    where = 'WHERE ' + ' AND '.join(clauses)
    with accounts.connect() as db:
        rows = db.execute(
            f"""SELECT w.account_id, w.id, w.title, w.url, w.published,
                       w.likes, w.collects, w.comments, w.shares,
                       a.name AS account_name, a.platform AS account_platform,
                       c.transcript, c.commerce_json, c.evidence_json
                FROM works w
                JOIN accounts a ON a.id=w.account_id
                LEFT JOIN work_content c ON c.account_id=w.account_id AND c.work_id=w.id
                {where}
                ORDER BY COALESCE(w.{sort}, 0) DESC, w.position ASC
                LIMIT ?""",
            (*params, limit),
        ).fetchall()
        work_dicts = [dict(r) for r in rows]
        sigs = analytics.work_signals_map(db, work_dicts)

    items = []
    for r in work_dicts:
        tr = (r.get('transcript') or '').strip()
        review = saved_review(r.get('commerce_json'), tr or r.get('title', ''))
        ev = {}
        if r.get('evidence_json'):
            try:
                ev = json.loads(r['evidence_json'])
            except (TypeError, ValueError):
                ev = {}
        sig = sigs.get((r['account_id'], r['id'])) or {}
        items.append({
            'account_id': r['account_id'],
            'account_name': r['account_name'],
            'platform': r['account_platform'],
            'work_id': r['id'],
            'title': r['title'],
            'url': r['url'] or '',
            'published': r['published'],
            'likes': r['likes'],
            'collects': r['collects'],
            'comments': r['comments'],
            'shares': r['shares'],
            'has_transcript': bool(tr),
            'transcript_preview': (tr[:240] + '…') if len(tr) > 240 else tr,
            'commerce': review,
            'hard_proof': bool(ev.get('hard_proof')),
            'hard_proof_labels': ev.get('labels') or [],
            'signals': sig,
        })
    return {'count': len(items), 'items': items}


def _tool_get_work_detail(args: dict) -> dict:
    aid = str(args.get('account_id') or '').strip()
    wid = str(args.get('work_id') or '').strip()
    if not aid or not wid:
        raise ValueError('account_id 和 work_id 不能为空')
    with accounts.connect() as db:
        acc = db.execute('SELECT id, name, platform, category FROM accounts WHERE id=?', (aid,)).fetchone()
        if not acc:
            raise ValueError('账号不存在')
        w = db.execute(
            'SELECT id, title, url, published, duration, likes, collects, comments, shares, note FROM works WHERE account_id=? AND id=?',
            (aid, wid),
        ).fetchone()
        if not w:
            raise ValueError('作品不存在')
        c = db.execute('SELECT * FROM work_content WHERE account_id=? AND work_id=?', (aid, wid)).fetchone()
        snaps = [
            dict(s) for s in db.execute(
                'SELECT captured_at, likes, collects, comments, shares FROM work_snapshots WHERE account_id=? AND work_id=? ORDER BY captured_at ASC LIMIT 30',
                (aid, wid),
            ).fetchall()
        ]
        w_dict = {**dict(w), 'account_id': aid}
        sig = analytics.work_signals_map(db, [w_dict]).get((aid, wid)) or {}
    c_dict = dict(c) if c else {}
    ev = {}
    if c_dict.get('evidence_json'):
        try:
            ev = json.loads(c_dict['evidence_json'])
        except (TypeError, ValueError):
            ev = {}
    return {
        'account': dict(acc),
        'work': dict(w),
        'transcript': c_dict.get('transcript', ''),
        'transcript_source': c_dict.get('transcript_source', ''),
        'analysis': c_dict.get('analysis', ''),
        'commerce': saved_review(c_dict.get('commerce_json'), c_dict.get('transcript') or w['title']),
        'evidence': ev,
        'signals': sig,
        'snapshots': snaps,
    }


def dispatch_tool(name: str, arguments: dict | None = None) -> dict:
    args = arguments if isinstance(arguments, dict) else {}
    if name == 'list_accounts':
        return _tool_list_accounts(args)
    if name == 'search_works':
        return _tool_search_works(args)
    if name == 'get_work_detail':
        return _tool_get_work_detail(args)
    if name == 'get_velocity_radar':
        with accounts.connect() as db:
            return analytics.velocity_radar(
                db,
                window_hours=int(args.get('window_hours') or 24),
                platform=str(args.get('platform') or 'all'),
                account_id=str(args.get('account_id') or ''),
                category=str(args.get('category') or ''),
                min_likes=int(args.get('min_likes') or 0),
                limit=int(args.get('limit') or 20),
                group_by_category=bool(args.get('group_by_category')),
            )
    if name == 'get_account_profile':
        aid = str(args.get('account_id') or '').strip()
        if not aid:
            raise ValueError('account_id 不能为空')
        with accounts.connect() as db:
            return analytics.account_profile(db, aid, days=int(args.get('days') or 30))
    if name == 'get_top_hooks':
        with accounts.connect() as db:
            items = analytics.top_hooks(
                db,
                platform=str(args.get('platform') or 'all'),
                account_id=str(args.get('account_id') or ''),
                sort_by=str(args.get('sort_by') or 'likes'),
                limit=int(args.get('limit') or 15),
            )
        return {'count': len(items), 'hooks': items}
    if name == 'search_channels_videos':
        return channels_intel.search_channels_videos(
            accounts, str(args.get('keyword') or ''), next_marker=str(args.get('next_marker') or ''),
        )
    if name == 'ingest_sph_links':
        return channels_intel.resolve_and_ingest_sph(
            accounts,
            str(args.get('text') or ''),
            category=str(args.get('category') or '手机随手收'),
            enrich_profile=bool(args.get('enrich_profile', True)),
        )
    if name == 'get_radar_status':
        return radar_scheduler.list_radar_state(accounts, limit_runs=int(args.get('limit_runs') or 15))
    raise KeyError(f'Unknown tool: {name}')


def read_resource(uri: str) -> dict:
    if uri == 'vca://summary':
        with accounts.connect() as db:
            acc_cnt = db.execute('SELECT COUNT(*) FROM accounts').fetchone()[0]
            work_cnt = db.execute('SELECT COUNT(*) FROM works WHERE position < 1000000').fetchone()[0]
            tr_cnt = db.execute("SELECT COUNT(*) FROM work_content WHERE TRIM(COALESCE(transcript,'')) <> ''").fetchone()[0]
            com_cnt = db.execute("SELECT COUNT(*) FROM work_content WHERE instr(COALESCE(commerce_json,''), '\"suspected\":true') > 0 OR instr(COALESCE(evidence_json,''), '\"hard_proof\":true') > 0").fetchone()[0]
            snap_cnt = db.execute('SELECT COUNT(*) FROM work_snapshots').fetchone()[0]
        return {
            'accounts': acc_cnt,
            'works': work_cnt,
            'transcripts': tr_cnt,
            'commerce_suspected': com_cnt,
            'snapshots': snap_cnt,
        }
    if uri == 'vca://radar/rising':
        with accounts.connect() as db:
            return analytics.velocity_radar(db, window_hours=24, limit=20)
    if uri.startswith('vca://accounts/'):
        rest = uri[len('vca://accounts/'):].strip('/')
        parts = [unquote(seg) for seg in rest.split('/')]
        if len(parts) == 2 and parts[1] == 'profile' and parts[0]:
            return dispatch_tool('get_account_profile', {'account_id': parts[0]})
        if len(parts) == 3 and parts[1] == 'works' and parts[0] and parts[2]:
            return dispatch_tool('get_work_detail', {'account_id': parts[0], 'work_id': parts[2]})
    raise ValueError(f'Unknown resource URI: {uri}')


def handle_rpc_request(msg: dict) -> dict | None:
    """Handle one JSON-RPC 2.0 MCP message and return response dict (or None for notifications)."""
    method = msg.get('method', '')
    req_id = msg.get('id')
    params = msg.get('params') or {}

    if method == 'notifications/initialized' or (req_id is None and method.startswith('notifications/')):
        return None

    def ok(result):
        return {'jsonrpc': '2.0', 'id': req_id, 'result': result}

    def err(code, message):
        return {'jsonrpc': '2.0', 'id': req_id, 'error': {'code': code, 'message': str(message)}}

    try:
        if method == 'initialize':
            client_proto = str(params.get('protocolVersion') or '').strip()
            negotiated = client_proto if client_proto in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
            return ok({
                'protocolVersion': negotiated,
                'capabilities': {'tools': {'listChanged': False}, 'resources': {'listChanged': False}},
                'serverInfo': SERVER_INFO,
            })
        if method == 'ping':
            return ok({})
        if method == 'tools/list':
            return ok({'tools': TOOLS})
        if method == 'tools/call':
            tname = params.get('name', '')
            targs = params.get('arguments') or {}
            try:
                data = dispatch_tool(tname, targs)
                return ok({
                    'content': [{'type': 'text', 'text': json.dumps(data, ensure_ascii=False, indent=2)}],
                    'isError': False,
                })
            except Exception as exc:
                return ok({
                    'content': [{'type': 'text', 'text': f'Error: {exc}'}],
                    'isError': True,
                })
        if method == 'resources/list':
            return ok({'resources': RESOURCES})
        if method == 'resources/templates/list':
            return ok({'resourceTemplates': RESOURCE_TEMPLATES})
        if method == 'resources/read':
            uri = str(params.get('uri') or '')
            data = read_resource(uri)
            return ok({
                'contents': [{
                    'uri': uri,
                    'mimeType': 'application/json',
                    'text': json.dumps(data, ensure_ascii=False, indent=2),
                }],
            })
        return err(-32601, f'Method not found: {method}')
    except Exception as exc:
        return err(-32000, str(exc))


def _read_message(stream) -> tuple[dict | None, str]:
    """Read either a Content-Length framed or newline-delimited JSON-RPC message."""
    while True:
        line = stream.readline()
        if not line:
            return None, 'ndjson'
        text = line.decode('utf-8', errors='replace').strip()
        if not text:
            continue
        if text.lower().startswith('content-length:'):
            length = int(text.split(':', 1)[1].strip())
            while True:
                hdr = stream.readline()
                if not hdr or hdr in (b'\r\n', b'\n'):
                    break
            body = stream.read(length)
            return json.loads(body.decode('utf-8')), 'lsp'
        return json.loads(text), 'ndjson'


def _write_message(stream, payload: dict, mode: str) -> None:
    raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    if mode == 'lsp':
        header = f'Content-Length: {len(raw)}\r\n\r\n'.encode('ascii')
        stream.write(header + raw)
    else:
        stream.write(raw + b'\n')
    stream.flush()


def _open_stdio_streams():
    """Return binary (stdin, stdout) streams, recovering inherited Win32 pipe handles in GUI builds."""
    stdin = getattr(sys.stdin, 'buffer', None)
    stdout = getattr(sys.stdout, 'buffer', None)
    if sys.platform.startswith('win'):
        import msvcrt

        invalid_handles = {0, -1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF}
        if stdin is None:
            h_in = ctypes.windll.kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
            if h_in not in invalid_handles:
                fd_in = msvcrt.open_osfhandle(h_in, os.O_RDONLY | os.O_BINARY)
                stdin = os.fdopen(fd_in, 'rb', buffering=0)
        else:
            try:
                msvcrt.setmode(stdin.fileno(), os.O_BINARY)
            except Exception:
                pass
        if stdout is None:
            h_out = ctypes.windll.kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
            if h_out not in invalid_handles:
                fd_out = msvcrt.open_osfhandle(h_out, os.O_WRONLY | os.O_BINARY)
                stdout = os.fdopen(fd_out, 'wb', buffering=0)
        else:
            try:
                msvcrt.setmode(stdout.fileno(), os.O_BINARY)
            except Exception:
                pass
    if stdin is None or stdout is None:
        raise RuntimeError('MCP stdio pipes are unavailable in current process')
    return stdin, stdout


def main() -> int:
    stdin, stdout = _open_stdio_streams()
    while True:
        try:
            msg, mode = _read_message(stdin)
        except Exception as exc:
            _write_message(stdout, {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': str(exc)}}, 'ndjson')
            continue
        if msg is None:
            return 0
        resp = handle_rpc_request(msg)
        if resp is not None:
            _write_message(stdout, resp, mode)


if __name__ == '__main__':
    raise SystemExit(main())
