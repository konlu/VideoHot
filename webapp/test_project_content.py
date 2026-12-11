import json
import time
import unittest
from pathlib import Path
from unittest.mock import patch
import accounts
import test_accounts

class ProjectContentTests(unittest.TestCase):
    setUp=test_accounts.AccountTests.setUp
    tearDown=test_accounts.AccountTests.tearDown
    sync=test_accounts.AccountTests.sync

    def wait_job(self,response):
        self.assertEqual(response.status_code,200,response.json)
        job=accounts.JOBS[response.json['id']]
        for _ in range(250):
            if job.get('finished_at'):return job
            time.sleep(.02)
        self.fail('Background job did not finish')

    def submit(self,mode='transcript',ids=None):
        return self.client.post(f'/api/library/accounts/{self.aid}/analyze',json={'ids':ids or ['1'],'mode':mode,'destination':'project'})

    def test_view_does_not_extract_and_local_save_never_creates_vault(self):
        self.sync(['1']);self.config.clear()
        endpoint=f'/api/library/accounts/{self.aid}/works/1/content'
        with patch('transcripts.acquire',return_value={'text':'只有口播有的检索词','source':'平台字幕'}) as acquire:
            initial=self.client.get(endpoint)
            self.assertEqual(initial.status_code,200)
            self.assertIn('文案1',initial.json['content']);acquire.assert_not_called()
            job=self.wait_job(self.submit())
            self.assertEqual(job['status'],'done',job);self.assertEqual(job['saved'],['1']);self.assertEqual(job['notes'],[])
            self.assertFalse(self.notes.VAULT.exists())
            self.assertIn('只有口播有的检索词',self.client.get(endpoint).json['content'])
            self.wait_job(self.submit());acquire.assert_called_once()
        saved=self.client.get(f'/api/library/accounts/{self.aid}/works?sort=saved').json
        self.assertEqual(saved['total'],1);self.assertTrue(saved['items'][0]['has_transcript'])
        found=self.client.get('/api/library/works',query_string={'q':'口播有的','group':'account'}).json
        self.assertEqual(found['total'],1);self.assertEqual(found['groups'][0]['id'],self.aid)
        with accounts.connect() as db:
            db.execute('UPDATE works SET data=? WHERE account_id=? AND id=?',(json.dumps({'id':'1','title':'刷新后的标题','is_video':True}),self.aid,'1'))
        self.assertEqual(self.client.get(endpoint).json['transcript'],'只有口播有的检索词')

    def test_failed_analysis_keeps_transcript_and_retry_reuses_it(self):
        self.sync(['1'])
        with patch('transcripts.acquire',return_value={'text':'保存成功的口播','source':'独立音频'}) as acquire:
            with patch.object(self.llm,'chat',side_effect=ValueError('模型临时失败')):
                job=self.wait_job(self.submit('video'));self.assertEqual(job['status'],'failed')
            self.assertEqual(accounts.read_content(self.aid,'1')['transcript'],'保存成功的口播')
            self.assertIn('模型临时失败',accounts.read_content(self.aid,'1')['error'])
            self.assertEqual(self.wait_job(self.submit('video'))['status'],'done')
            acquire.assert_called_once()
        found=self.client.get('/api/library/works',query_string={'q':'保存成功的口播'}).json
        self.assertEqual(found['total'],1)

    def test_export_is_separate_idempotent_and_uses_stored_content(self):
        self.sync(['1']);accounts.save_content(self.aid,'1',transcript='项目口播',transcript_source='本地测试',analysis='项目分析',analysis_mode='video')
        endpoint=f'/api/library/accounts/{self.aid}/export'
        with patch('transcripts.acquire') as acquire,patch.object(self.llm,'chat') as chat:
            one=self.client.post(endpoint,json={'ids':['1']});two=self.client.post(endpoint,json={'ids':['1','1']})
            self.assertEqual(one.status_code,200,one.json);self.assertEqual(one.json['paths'],two.json['paths'])
            text=Path(one.json['paths'][0]).read_text(encoding='utf-8');self.assertIn('项目口播',text);self.assertNotIn('项目分析',text)
            self.assertEqual(len(list(self.notes.VAULT.rglob('*.md'))),1);acquire.assert_not_called();chat.assert_not_called()
            accounts.save_content(self.aid,'1',transcript='新的口播')
            self.assertTrue(self.client.get(f'/api/library/accounts/{self.aid}/works/1/content').json['export_stale'])
            self.client.post(endpoint,json={'ids':['1']})
            self.assertIn('新的口播',Path(one.json['paths'][0]).read_text(encoding='utf-8'))
        self.assertFalse(self.client.get(f'/api/library/accounts/{self.aid}/works/1/content').json['export_stale'])
        self.assertEqual(self.client.post(endpoint,json={'ids':['missing']}).status_code,400)

    def test_export_skips_videos_without_transcript(self):
        self.sync(['1','2'])
        accounts.save_content(self.aid,'1',transcript='完整口播正文',transcript_source='本地测试')
        endpoint=f'/api/library/accounts/{self.aid}/export'
        mixed=self.client.post(endpoint,json={'ids':['1','2']})
        self.assertEqual(mixed.status_code,200,mixed.json)
        self.assertEqual(mixed.json['count'],1)
        self.assertEqual(mixed.json['skipped'],1)
        text=Path(mixed.json['paths'][0]).read_text(encoding='utf-8')
        self.assertIn('完整口播正文',text)
        self.assertIn('## 口播逐字稿',text)
        listed={item['id']:item for item in self.client.get(f'/api/library/accounts/{self.aid}/works').json['items']}
        self.assertTrue(listed['1']['note'])
        self.assertFalse(listed['2']['note'])
        empty=self.client.post(endpoint,json={'ids':['2']})
        self.assertEqual(empty.status_code,400)
        self.assertIn('口播',empty.json['error'])
        self.assertEqual(len(list(self.notes.VAULT.rglob('*.md'))),1)

    def test_new_transcript_rewrites_existing_obsidian_note(self):
        self.sync(['1'])
        dest=Path(self.notes.VAULT)/self.notes.LIBRARY_SUBDIR/'对标账号'/'知识'/'旧导出.md'
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text('# 文案1\n\n## 原始发布文案\n\n文案1\n', encoding='utf-8')
        with accounts.connect() as db:
            db.execute('UPDATE works SET note=? WHERE account_id=? AND id=?',(str(dest),self.aid,'1'))
        with patch('transcripts.acquire',return_value={'text':'处理完成后的口播','source':'平台字幕'}):
            self.wait_job(self.submit())
        updated=dest.read_text(encoding='utf-8')
        self.assertIn('处理完成后的口播',updated)
        self.assertIn('## 口播逐字稿',updated)

    def test_bulk_only_missing_skips_saved_and_nonvideo(self):
        self.sync(['1','2','3']);accounts.save_content(self.aid,'1',transcript='已有口播')
        with accounts.connect() as db:
            db.execute('UPDATE works SET data=? WHERE account_id=? AND id=?',(json.dumps({'id':'3','title':'图文','is_video':False}),self.aid,'3'))
        self.config.clear()
        endpoint=f'/api/library/accounts/{self.aid}/build-transcripts'
        with patch('transcripts.acquire',return_value={'text':'第二条口播','source':'平台字幕'}) as acquire:
            job=self.wait_job(self.client.post(endpoint,json={}))
            self.assertEqual(job['ids'],['2']);self.assertEqual(job['destination'],'project');self.assertEqual(job['status'],'done')
            acquire.assert_called_once()
            self.assertEqual(self.client.post(endpoint,json={}).json['count'],0)
        self.assertFalse(self.notes.VAULT.exists())

    def test_empty_transcript_is_retryable_not_marked_saved(self):
        self.sync(['1'])
        with patch('transcripts.acquire',return_value={'text':'','source':'平台字幕'}):
            job=self.wait_job(self.submit());self.assertEqual(job['status'],'failed')
        result=self.client.get(f'/api/library/accounts/{self.aid}/works?sort=saved').json
        self.assertEqual(result['total'],0)
        self.assertIn('没有识别',accounts.read_content(self.aid,'1')['error'])

    def test_archived_note_without_project_row_is_readable(self):
        self.sync(['1'])
        dest = Path(self.notes.VAULT)/self.notes.LIBRARY_SUBDIR/'对标账号'/'知识'/'旧归档_transcript.md'
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text('---\naccount: "测试账号"\n---\n\n# 文案1\n\n## 原始发布文案\n\n文案1\n\n## 口播逐字稿\n\n来源：视频音轨转写\n\n归档里才有的口播正文\n', encoding='utf-8')
        with accounts.connect() as db:
            db.execute('UPDATE works SET note=? WHERE account_id=? AND id=?', (str(dest), self.aid, '1'))
        listed = self.client.get(f'/api/library/accounts/{self.aid}/works').json['items'][0]
        self.assertTrue(listed['note'])
        self.assertTrue(listed['has_transcript'])
        content = self.client.get(f'/api/library/accounts/{self.aid}/works/1/content').json
        self.assertIn('归档里才有的口播正文', content['transcript'])
        self.assertIn('归档里才有的口播正文', content['content'])

    def test_bulk_transcripts_reuse_archived_notes(self):
        self.sync(['1'])
        dest = Path(self.notes.VAULT)/self.notes.LIBRARY_SUBDIR/'旧归档_transcript.md'
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text('# 文案1\n\n## 口播逐字稿\n\n来源：旧归档\n\n旧归档口播\n', encoding='utf-8')
        with accounts.connect() as db:
            db.execute('UPDATE works SET note=? WHERE account_id=? AND id=?', (str(dest), self.aid, '1'))
        self.config.clear()
        with patch('transcripts.acquire') as acquire:
            result = self.client.post(f'/api/library/accounts/{self.aid}/build-transcripts', json={})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json['count'], 0)
            acquire.assert_not_called()
        self.assertEqual(self.client.get(f'/api/library/accounts/{self.aid}/works/1/content').json['transcript'], '旧归档口播')

    def test_export_note_layout_splits_tags_and_paragraphs(self):
        self.sync(['1'])
        with accounts.connect() as db:
            db.execute('UPDATE works SET data=? WHERE account_id=? AND id=?',
                       (json.dumps({'id':'1','title':'去世七十年，血脉未断流。\n#人物故事 #林徽因','is_video':True,'likes':10,'url':'https://example.com/v/1'}),self.aid,'1'))
        wrapped='你一定很好奇，林徽因去世70年了。那他的血脉现在在哪呢？林家三代都在做事。\n族的血脉还在延续。今天咱们看看后人。再说说他的女儿梁再冰。'
        accounts.save_content(self.aid,'1',transcript=wrapped,transcript_source='视频音轨转写')
        text=Path(self.client.post(f'/api/library/accounts/{self.aid}/export',json={'ids':['1']}).json['paths'][0]).read_text(encoding='utf-8')
        self.assertIn('\n# 去世七十年，血脉未断流。\n',text)
        self.assertIn('标签：人物故事 · 林徽因',text)
        self.assertIn('> 去世七十年，血脉未断流。',text)
        self.assertIn('- 人物故事',text)
        self.assertIn('- 林徽因',text)
        self.assertNotRegex(text,r'(?m)^#人物故事')
        body=text.split('## 口播逐字稿',1)[1]
        self.assertIn('来源：视频音轨转写',body)
        self.assertNotIn('做事。\n族的血脉',body)
        self.assertIn('\n\n',body.strip())
        self.assertIn('族的血脉还在延续',body)


class TranscriptLayoutTests(unittest.TestCase):
    def test_split_caption_tags(self):
        caption,tags=accounts.split_caption_tags('去世七十年，血脉未断流。\n#人物故事 #林徽因 #家风传承')
        self.assertEqual(caption,'去世七十年，血脉未断流。')
        self.assertEqual(tags,['人物故事','林徽因','家风传承'])

    def test_format_transcript_unwraps_and_breaks_paragraphs(self):
        self.assertEqual(accounts.unwrap_transcript('血肉模糊。\n一个10岁的孩子'),'血肉模糊。一个10岁的孩子')
        self.assertIn('家族的血脉',accounts.unwrap_transcript('还有一个家族。\n族的血脉。'))
        self.assertIn('种子。1938年',accounts.unwrap_transcript('一颗要为这个国家做点什么的种。\n子1938年，秦怡16岁。'))
        self.assertIn('对着墙壁练',accounts.unwrap_transcript('就这一句台词，他对着。\n墙壁练的千百遍。'))
        self.assertIn('姑娘在枪林弹雨',accounts.unwrap_transcript('1个16岁的姑娘在。\n枪林弹雨里包扎伤口。'))
        self.assertIn('一股不服输',accounts.unwrap_transcript('他骨子里有一股劲一股不。\n不服输不怕事的劲。'))
        raw='你一定很好奇，林徽因去世70年了。那他的血脉现在在哪呢？林家三代都在做事。\n族的血脉还在延续。今天咱们看看后人。再说说他的女儿梁再冰。'
        text=accounts.format_transcript(raw)
        self.assertNotIn('做事。\n族的血脉',text)
        self.assertIn('族的血脉还在延续',text)
        self.assertGreater(text.count('\n\n'),0)
        self.assertTrue(all('\n' not in para for para in text.split('\n\n')))

    def test_format_transcript_turns_asr_wraps_into_markdown_paragraphs(self):
        source=('1938年，上海码头，1个16岁的姑娘偷偷买了船票，揣着几10块钱，独自登上了去前线的船，她叫秦怡。这一去，她再也没回头。您说1个16岁的上海姑娘不好好在家待着泡前线去干什么？因为她10岁那年在家门口亲眼看见了战争的模样，炮火纷飞，血肉模糊。\n'
                '一个10岁的孩子从那天起就知道这世上没有安稳日子，只有挺身而出。秦怡1922年出生在上海浦东，原名秦德和家里排行第六，父亲在洋行做帐房先生，常带他去看电影，从小就埋下了艺术的种子，可秦怡不是那种安安静静的大家闺秀，他骨子里有一股劲一股不。\n'
                '不服输不怕事的劲。1932年，秦移10岁，128事变爆发，他在家门口亲眼看见炮火纷飞，看见血肉模糊的伤员，他还跟着红十字会去占地帮忙。一个10岁的孩子就这样看见了战争最残酷的模样。从那天起，他心里就埋下了一颗种子，一颗要为这个国家做点什么的种。\n'
                '子1938年，秦怡16岁，抗日战争全面爆发，他偷偷买了船票，揣着几10块钱瞒着家人独自登上了去前线的船，1个16岁的姑娘就这样离开了家，奔赴了战场。这一去，他再也没有回头。到了前线，秦怡当了战地护士，在战场上抢救伤员。1个16岁的姑娘在。\n'
                '枪林弹雨里台伤员包扎伤口，他不怕吗？他怕，可他更怕的是这个国家亡了，所有人都没有家了。后来秦怡到了重庆，被一个话剧导演相中加入了中万剧团。他演的第一部话剧叫中国万岁，全剧只有一句台词，就是四个字，我也要去，就这一句台词，他对着。\n'
                '墙壁练的千百遍。')
        text=accounts.format_transcript(source)
        self.assertNotIn('\n子1938',text)
        self.assertIn('种子。1938年',text)
        self.assertIn('对着墙壁',text)
        self.assertIn('姑娘在枪林弹雨',text)
        paras=text.split('\n\n')
        self.assertGreaterEqual(len(paras),4)
        self.assertTrue(all('\n' not in para for para in paras))

if __name__=='__main__':unittest.main()
