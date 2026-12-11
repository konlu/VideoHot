import json
import unittest
from unittest.mock import Mock, patch
import accounts
import test_project_content
from commerce_ai import analyze_commerce, saved_review


class CommerceTests(unittest.TestCase):
    setUp = test_project_content.ProjectContentTests.setUp
    tearDown = test_project_content.ProjectContentTests.tearDown
    sync = test_project_content.ProjectContentTests.sync
    wait_job = test_project_content.ProjectContentTests.wait_job
    submit = test_project_content.ProjectContentTests.submit

    def reply(self, quote='链接在小黄车里。', product='小黄车'):
        return json.dumps({'status':'suspected','product':product,'reason':'故事结尾转入产品销售',
                           'evidence':[{'quote':quote,'kind':'购买引导','reason':'引导到商品入口'}]},ensure_ascii=False)

    def test_full_text_exact_evidence_and_stale(self):
        text='人物故事。'*4000+'链接在小黄车里。'
        chat=Mock(return_value=self.reply())
        result=analyze_commerce(chat,{'model':'deepseek-v4-flash'},text,'transcript')
        self.assertEqual(json.loads(chat.call_args.args[1][1]['content'])['text'],text)
        self.assertTrue(result['suspected'])
        self.assertEqual(result['model'],'deepseek-v4-flash')
        self.assertEqual(saved_review(json.dumps(result),text),result)
        self.assertEqual(saved_review(json.dumps(result),text+'改动')['status'],'unreviewed')

    def test_hallucinated_evidence_and_invalid_json_fail(self):
        for reply in [self.reply('编造的原文'), self.reply(product='编造产品'), '不是 JSON', '{"status":"no_signal","evidence":[]}']:
            with self.assertRaises(ValueError):
                analyze_commerce(Mock(return_value=reply),{},'链接在小黄车里。','transcript')

    def test_persisted_review_and_failure_retry_reuses_transcript(self):
        self.sync(['1']);accounts.save_content(self.aid,'1',transcript='链接在小黄车里。')
        endpoint=f'/api/library/accounts/{self.aid}/works'
        self.assertEqual(self.client.get(endpoint).json['items'][0]['commerce']['status'],'unreviewed')
        with patch('transcripts.acquire') as acquire:
            with patch.object(self.llm,'chat',return_value=self.reply('错误引用')):
                self.assertEqual(self.wait_job(self.submit('video'))['status'],'failed')
            self.assertEqual(self.client.get(endpoint+'/1/content').json['commerce']['status'],'error')
            with patch.object(self.llm,'chat',return_value=self.reply()):
                self.assertEqual(self.wait_job(self.submit('video'))['status'],'done')
            acquire.assert_not_called()
        detail=self.client.get(endpoint+'/1/content').json
        self.assertEqual(detail['commerce'],self.client.get(endpoint).json['items'][0]['commerce'])
        self.assertTrue(detail['commerce']['suspected']);self.assertEqual(detail['error'],'')

    def test_no_key_prevents_job_and_model_call(self):
        self.sync(['1']);self.config.clear()
        with patch.object(self.llm,'chat') as chat:
            self.assertEqual(self.submit('video').status_code,400);chat.assert_not_called()

    def test_title_only_review(self):
        self.sync(['1'])
        with patch.object(self.llm,'chat',return_value=json.dumps({'status':'no_signal','product':'','reason':'仅普通标题','evidence':[]})) as chat:
            self.assertEqual(self.wait_job(self.submit('text'))['status'],'done')
            self.assertEqual(chat.call_count,1)
        result=self.client.get(f'/api/library/accounts/{self.aid}/works/1/content').json
        self.assertEqual(result['commerce']['source'],'title')
        self.assertEqual(result['commerce']['status'],'no_signal')
        self.assertEqual(result['analysis'],'')
        self.assertNotIn('## 分析',result['content'])
        self.assertTrue(self.client.get(f'/api/library/accounts/{self.aid}/works').json['items'][0]['has_analysis'])

    def test_video_job_only_reviews_commerce_and_does_not_add_copy(self):
        self.sync(['1'])
        accounts.save_content(self.aid,'1',transcript='人物故事。链接在小黄车里。',transcript_source='平台字幕',
                               analysis='一、标题吸引力\n苦难线：丧夫、逃难',analysis_mode='video')
        with patch('transcripts.acquire') as acquire, patch.object(self.llm,'chat',return_value=self.reply()) as chat:
            self.assertEqual(self.wait_job(self.submit('video'))['status'],'done')
            acquire.assert_not_called();self.assertEqual(chat.call_count,1)
        detail=self.client.get(f'/api/library/accounts/{self.aid}/works/1/content').json
        self.assertEqual(detail['analysis'],'')
        self.assertNotIn('## 分析',detail['content']);self.assertNotIn('标题吸引力',detail['content'])
        self.assertIn('人物故事。链接在小黄车里。',detail['content'])
        self.assertTrue(detail['commerce']['suspected']);self.assertEqual(detail['commerce']['excerpts'],['链接在小黄车里。'])
        listed=self.client.get(f'/api/library/accounts/{self.aid}/works').json['items'][0]
        self.assertTrue(listed['has_analysis'])
        saved=self.client.get(f'/api/library/accounts/{self.aid}/works?sort=saved').json
        self.assertEqual(saved['total'],1)

    def test_bulk_saved_reviews_only_unreviewed_transcripts(self):
        from commerce_ai import source_hash
        self.sync(['1','2','3'])
        reviewed={'status':'no_signal','product':'','reason':'已审','evidence':[],'suspected':False,'source':'transcript',
                  'source_hash':source_hash('已审口播')}
        accounts.save_content(self.aid,'1',transcript='链接在小黄车里。')
        accounts.save_content(self.aid,'2',transcript='已审口播',commerce_json=json.dumps(reviewed,ensure_ascii=False))
        endpoint=f'/api/library/accounts/{self.aid}/build-reviews'
        with patch('transcripts.acquire') as acquire, patch.object(self.llm,'chat',return_value=self.reply()) as chat:
            empty=self.client.post(endpoint,json={})
            self.assertEqual(empty.status_code,200,empty.json)
            job=self.wait_job(empty)
            self.assertEqual(job['ids'],['1']);self.assertEqual(job['mode'],'video')
            self.assertEqual(job['destination'],'project');self.assertEqual(job.get('kind'),'saved-reviews')
            acquire.assert_not_called();self.assertEqual(chat.call_count,1)
            self.assertEqual(self.client.post(endpoint,json={}).json['count'],0)
        detail=self.client.get(f'/api/library/accounts/{self.aid}/works/1/content').json
        self.assertTrue(detail['commerce']['suspected']);self.assertNotIn('## 分析',detail['content'])

    def test_bulk_saved_reviews_requires_key(self):
        self.sync(['1']);accounts.save_content(self.aid,'1',transcript='链接在小黄车里。')
        self.config.clear()
        with patch.object(self.llm,'chat') as chat:
            self.assertEqual(self.client.post(f'/api/library/accounts/{self.aid}/build-reviews',json={}).status_code,400)
            chat.assert_not_called()

    def test_commerce_sort_lists_only_suspected_videos(self):
        from commerce_ai import source_hash
        self.sync(['1','2','3'])
        suspected={'status':'suspected','product':'小黄车','reason':'购买引导','evidence':[],'suspected':True,'source':'transcript',
                   'source_hash':source_hash('链接在小黄车里。'),'excerpts':['链接在小黄车里。']}
        clean={'status':'no_signal','product':'','reason':'无推广','evidence':[],'suspected':False,'source':'transcript',
               'source_hash':source_hash('人物故事。')}
        accounts.save_content(self.aid,'1',transcript='链接在小黄车里。',commerce_json=json.dumps(suspected,ensure_ascii=False))
        accounts.save_content(self.aid,'2',transcript='人物故事。',commerce_json=json.dumps(clean,ensure_ascii=False))
        accounts.save_content(self.aid,'3',transcript='还没识别')
        result=self.client.get(f'/api/library/accounts/{self.aid}/works?sort=commerce')
        self.assertEqual(result.status_code,200)
        self.assertTrue(result.json['commerce'])
        self.assertEqual(result.json['total'],1)
        self.assertEqual(result.json['items'][0]['id'],'1')
        grouped=self.client.get('/api/library/works',query_string={'sort':'commerce','group':'account'}).json
        self.assertEqual(grouped['total'],1)
        self.assertEqual(grouped['groups'][0]['id'],self.aid)
        unanalyzed=self.client.get(f'/api/library/accounts/{self.aid}/works?commerce=1').json
        self.assertEqual(unanalyzed['total'],1)
        self.assertTrue(unanalyzed['commerce'])
        none=self.client.get(f'/api/library/accounts/{self.aid}/works?sort=commerce').json
        self.assertEqual({item['id'] for item in none['items']},{'1'})

    def test_commerce_filter_ignores_unanalyzed_account(self):
        self.sync(['1','2'])
        result=self.client.get(f'/api/library/accounts/{self.aid}/works?sort=commerce&commerce=1')
        self.assertEqual(result.status_code,200)
        self.assertTrue(result.json['commerce'])
        self.assertEqual(result.json['total'],0)
        self.assertEqual(result.json['items'],[])


if __name__=='__main__':unittest.main()
