"""Offline refresh, v2 migration, and SQL/FTS contract regressions."""
import asyncio
import contextlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask

import accounts
import douyin_fetch
import library_db
from commerce_ai import source_hash


def feed(ids, marker=''):
    return {'object':[{'id':wid,'likeCount':len(wid),'objectDesc':{'description':'作品'+wid}}
                      for wid in ids], 'lastBuffer':marker}


class PhaseOneTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root/'library.sqlite3'
        self.enterContext(patch.object(accounts,'DB',self.path))
        self.enterContext(patch.object(accounts.time,'sleep'))
        app = Flask(__name__)
        accounts.register(app,lambda:{},SimpleNamespace(VAULT=self.root/'vault'),None,None)
        self.client = app.test_client()

    def account(self, name='a'):
        aid=self.client.post('/api/library/accounts',json={'platform':'channels','remote_id':name}).json['id']
        return {'id':aid,'remote_id':name,'platform':'channels'}

    def sync(self, account, pages, *options):
        with patch.object(accounts,'wx',side_effect=pages) as wx:
            accounts.refresh(account,*options)
        return wx.call_count

    def test_pins_new_then_known_stop_and_keep_unvisited_active(self):
        a=self.account()
        old=[str(i) for i in range(15)]
        self.sync(a,[feed(old)])
        self.client.post('/api/library/accounts/'+a['id']+'/seen')
        self.assertEqual(self.sync(a,[feed(old[:2]+['new']+old[2:9],'next')]),1)
        rows=self.client.get('/api/library/works').json['items']
        self.assertEqual([x['id'] for x in rows],['new']+old)
        self.assertEqual([x['id'] for x in rows if x['new']],['new'])
        self.assertFalse(any(x['cached'] for x in rows))
        with accounts.connect() as db:
            self.assertEqual([r[0] for r in db.execute('SELECT position FROM works ORDER BY position')],list(range(16)))

    def test_skip_three_pins_across_page_boundary(self):
        a=self.account()
        self.sync(a,[feed(['p1','p2','p3','seen','old'])])
        pages=[feed(['p1','p2','p3'],'a'),feed(['n','seen'],'b'),feed(['old'],'c')]
        self.assertEqual(self.sync(a,pages),3)
        self.assertEqual(self.client.get('/api/library/works').json['items'][0]['id'],'n')

    def test_five_pages_write_each_work_once(self):
        a=self.account()
        pages=[feed([str(i*5+j) for j in range(5)],str(i+1) if i<4 else '') for i in range(5)]
        with accounts.connect() as db:
            db.execute('CREATE TABLE writes(kind TEXT)')
            for kind in ('INSERT','UPDATE'):
                db.execute(f"CREATE TRIGGER log_{kind} AFTER {kind} ON works BEGIN INSERT INTO writes VALUES('{kind}'); END")
        self.assertEqual(self.sync(a,pages,'full'),5)
        with accounts.connect() as db:
            self.assertEqual(dict(db.execute('SELECT kind,count(*) FROM writes GROUP BY kind')),{'INSERT':25})
            self.assertEqual([r[0] for r in db.execute('SELECT position FROM works ORDER BY position')],list(range(25)))

    def test_recent_and_partial_full_do_not_invent_cached_works(self):
        a=self.account()
        self.assertEqual(self.sync(a,[feed(['a'],'1'),feed(['b'],'2'),feed(['c'],'3')]),3)
        self.assertFalse(self.client.get('/api/library/accounts').json['items'][0]['history_complete'])
        self.sync(a,[feed(['b'],'1')],'full',1)
        rows=self.client.get('/api/library/works').json['items']
        self.assertEqual([w['id'] for w in rows],['b','a','c'])
        self.assertFalse(any(w['cached'] for w in rows))
        self.sync(a,[feed(['c'],'next'),ValueError('模拟中断')],'full')
        self.assertFalse(any(w['cached'] for w in self.client.get('/api/library/works').json['items']))
        self.sync(a,[feed(['a'])],'full')
        self.assertTrue(self.client.get('/api/library/accounts').json['items'][0]['history_complete'])
        self.assertEqual([w['id'] for w in self.client.get('/api/library/works').json['items'] if not w['cached']],['a'])

    def test_migration_backup_idempotence_and_media_round_trip(self):
        old=sqlite3.connect(self.path)
        self.addCleanup(old.close)
        old.execute('PRAGMA journal_mode=WAL')
        for sql in library_db.SCHEMA:
            old.execute(sql)
        old.execute("ALTER TABLE work_content ADD COLUMN commerce_json TEXT DEFAULT ''")
        old.execute("INSERT INTO accounts(id,platform,name) VALUES('a','channels','测试')")
        raw={'id':'w','createtime':123,'objectNonceId':'nonce','unused':'x'*50000,'objectDesc':{
            'media':[{'url':'video','urlToken':'token','decodeKey':'key','audio':{'url':'audio'},
                      'spec':[{'fileFormat':'fmt','fileSize':7,'noise':1}]}]}}
        old.execute("INSERT INTO works VALUES('a','w',0,?,'first','note.md',1)",
                    (json.dumps({'id':'w','title':'保留标题','raw':raw}),))
        old.execute("INSERT INTO work_content(account_id,work_id,transcript,commerce_json) VALUES('a','w','中文逐字稿','{}')")
        old.commit()
        self.assertTrue(Path(str(self.path)+'-wal').exists())
        with accounts.connect() as db:
            row=db.execute('SELECT title,published,data,media_meta,note,unseen FROM works').fetchone()
            self.assertEqual((row['title'],row['published'],row['note'],row['unseen']),('保留标题',123,'note.md',1))
            self.assertNotIn('unused',row['data']+row['media_meta'])
            media=json.loads(row['media_meta'])
            self.assertEqual(media['objectNonceId'],'nonce')
            self.assertEqual(media['objectDesc']['media'][0]['urlToken'],'token')
            self.assertEqual(media['objectDesc']['media'][0]['spec'],[{'fileFormat':'fmt','fileSize':7}])
            self.assertEqual(tuple(db.execute('SELECT transcript,commerce_json FROM work_content').fetchone()),('中文逐字稿','{}'))
        bak=Path(str(self.path)+'.pre_v2.bak')
        stamp=bak.stat().st_mtime_ns
        with contextlib.closing(sqlite3.connect(bak)) as backup:
            self.assertEqual(json.loads(backup.execute('SELECT data FROM works').fetchone()[0])['raw'],raw)
            self.assertFalse(backup.execute('SELECT 1 FROM schema_migrations WHERE name=?',(library_db.V2,)).fetchone())
        with accounts.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM schema_migrations WHERE name=?',(library_db.V2,)).fetchone()[0],1)
            self.assertEqual([db.execute('PRAGMA '+k).fetchone()[0] for k in ('journal_mode','synchronous','temp_store','busy_timeout')],['wal',1,2,30000])
        self.assertEqual(bak.stat().st_mtime_ns,stamp)
        self.assertEqual(self.client.get('/api/library/works?q=逐字稿').json['total'],1)

    def test_sql_sort_pagination_and_literal_full_text(self):
        a=self.account()
        docs=[]
        with accounts.connect() as db:
            for n in range(90):
                wid=str(n)
                item={'id':wid,'title':'作品'+wid+'中文','published':None if n%5==0 else n,
                      **{k:(n*j)%17 for j,k in enumerate(('likes','collects','comments','shares'),1)}}
                doc='Straße 百分%_短语' if n%3==0 else ''
                analysis='分析末尾测' if n%4==0 else ''
                review={'status':'suspected','source_hash':source_hash(doc or item['title'])} if n%6==0 else {}
                note='archive' if n%7==0 else ''
                db.execute('INSERT INTO works(account_id,id,position,data,note) VALUES(?,?,?,?,?)',
                           (a['id'],wid,n,json.dumps(item),note))
                db.execute('INSERT INTO work_content(account_id,work_id,transcript,analysis,commerce_json) VALUES(?,?,?,?,?)',
                           (a['id'],wid,doc,analysis,json.dumps(review) if review else ''))
                docs.append((item,doc,analysis,review,note))
        for endpoint in ('/api/library/works','/api/library/accounts/'+a['id']+'/works'):
            for sort in ('platform','likes','collects','comments','shares','published','saved','commerce','archived'):
                ref=[d for d in docs if (sort!='saved' or any(d[1:4])) and
                     (sort!='commerce' or d[3]) and (sort!='archived' or d[4])]
                if sort in ('likes','collects','comments','shares','published'):
                    ref.sort(key=lambda d:(d[0][sort] is None,-(d[0][sort] or 0)))
                pages=[self.client.get(endpoint,query_string={'page':p,'sort':sort}).json for p in (1,2,3)]
                self.assertEqual(pages[0]['total'],len(ref))
                self.assertEqual([x['id'] for page in pages for x in page['items']],[d[0]['id'] for d in ref],sort)
            for q in ('中文','文','作品1','STRASSE','%_','尾测','分析末','文\nstr','不存在'):
                expected=sum(q.casefold() in '\n'.join([d[0]['title'],d[1],d[2]]).casefold() for d in docs)
                self.assertEqual(self.client.get(endpoint,query_string={'q':q}).json['total'],expected,q)

    def test_fts_update_and_delete_with_same_work_id_across_accounts(self):
        a,b=self.account('a'),self.account('b')
        for x in (a,b):
            self.sync(x,[feed(['same'])])
            accounts.save_content(x['id'],'same',transcript='旧内容',analysis='测试分析')
        accounts.save_content(a['id'],'same',transcript='修改正文')
        self.assertEqual(self.client.get('/api/library/works?q=旧内容').json['total'],1)
        self.assertEqual(self.client.get('/api/library/works?q=正文').json['total'],1)
        self.client.delete('/api/library/accounts/'+b['id'])
        self.assertEqual(self.client.get('/api/library/works?q=旧内容').json['total'],0)
        with accounts.connect() as db:
            db.execute("INSERT INTO works_fts(works_fts,rank) VALUES('integrity-check',1)")

    def test_douyin_stops_without_next_sleep(self):
        cfg={'url':'https://www.douyin.com/user/test','known_ids':['1','2',*map(str,range(4,12))]}
        class Crawler:
            async def fetch_user_post(self,model):
                return {'aweme_list':[{'aweme_id':str(i)} for i in range(1,11)],'has_more':True,'max_cursor':2}
        with patch('douyin_fetch.asyncio.sleep') as sleep:
            result=asyncio.run(douyin_fetch.fetch_account(Crawler(),dict,cfg,None))
        self.assertTrue(result['limited'])
        self.assertEqual(len(result['items']),10)
        sleep.assert_not_called()

    def test_batch_error_is_per_account(self):
        rows=[]
        with accounts.connect() as db:
            for aid in ('a','b','c'):
                db.execute("INSERT INTO accounts(id,platform,source) VALUES(?,'douyin','test')",(aid,))
                rows.append(dict(id=aid,platform='douyin',source='test'))
        events=[{'id':'a','error':'失败'},{'id':'b','page_items':[{'aweme_id':'ok'}]},
                {'id':'b','done':True,'exhausted':True}]
        with patch.object(accounts,'douyin_events',return_value=iter(events)) as batch:
            accounts.refresh_accounts(rows,'incremental',None)
        batch.assert_called_once()
        with accounts.connect() as db:
            states={r['id']:dict(r) for r in db.execute('SELECT * FROM accounts')}
            self.assertTrue(states['a']['error'])
            self.assertTrue(states['c']['error'])
            self.assertEqual(states['b']['error'],'')
            self.assertTrue(states['b']['refreshed'])


if __name__=='__main__':
    unittest.main()
