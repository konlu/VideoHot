import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import server
import llm


class ModelConfigTests(unittest.TestCase):
    def test_key_saved_not_returned_and_blank_preserves(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(server,'CONFIG_PATH',Path(tmp)/'config.json'):
            client=server.app.test_client()
            self.assertEqual(client.post('/api/config',json={'model':'deepseek-v4-flash','provider':'deepseek','base_url':'https://api.deepseek.com','api_key':'test-private-key'}).status_code,200)
            result=client.get('/api/config').json
            self.assertTrue(result['has_key']);self.assertNotIn('api_key',result)
            client.post('/api/config',json={'api_key':''})
            self.assertEqual(server.load_config()['api_key'],'test-private-key')

    def _ok(self, content='可用', **choice):
        response=Mock(status_code=200)
        message={'content':content}
        choice.setdefault('message', message)
        response.json.return_value={'choices':[choice]}
        return response

    def test_requested_model_sent_to_api(self):
        with patch.object(llm.requests,'post',return_value=self._ok()) as post:
            llm.chat({'provider':'deepseek','model':'deepseek-v4-flash','base_url':'https://api.deepseek.com','api_key':'test-key'},[{'role':'user','content':'测试'}])
            self.assertEqual(post.call_args.args[0],'https://api.deepseek.com/chat/completions')
            self.assertEqual(post.call_args.kwargs['json']['model'],'deepseek-v4-flash')

    def test_v4_disables_thinking_so_analysis_gets_final_text(self):
        with patch.object(llm.requests,'post',return_value=self._ok()) as post:
            llm.chat({'provider':'deepseek','model':'deepseek-v4-flash','base_url':'https://api.deepseek.com','api_key':'test-key'},[{'role':'user','content':'测试'}])
            self.assertEqual(post.call_args.kwargs['json']['thinking'], {'type':'disabled'})

    def test_legacy_chat_model_does_not_send_thinking(self):
        with patch.object(llm.requests,'post',return_value=self._ok()) as post:
            llm.chat({'provider':'deepseek','model':'deepseek-chat','base_url':'https://api.deepseek.com','api_key':'test-key'},[{'role':'user','content':'测试'}])
            self.assertNotIn('thinking', post.call_args.kwargs['json'])

    def test_empty_content_after_reasoning_retries_without_thinking(self):
        empty=self._ok('', finish_reason='length')
        empty.json.return_value={'choices':[{'finish_reason':'length','message':{'content':'','reasoning_content':'长篇思考过程'}}]}
        with patch.object(llm.requests,'post',side_effect=[empty, self._ok('## 文案分析')]) as post:
            out=llm.chat({'provider':'deepseek','model':'deepseek-v4-flash','base_url':'https://api.deepseek.com','api_key':'test-key','thinking':True},[{'role':'user','content':'分析'}], max_tokens=512)
        self.assertEqual(out,'## 文案分析')
        self.assertEqual(post.call_args_list[0].kwargs['json']['thinking'], {'type':'enabled'})
        self.assertEqual(post.call_args_list[1].kwargs['json']['thinking'], {'type':'disabled'})
        self.assertGreater(post.call_args_list[1].kwargs['json']['max_tokens'], 512)

    def test_blank_or_null_content_raises_instead_of_returning_empty(self):
        for payload in (
            {'choices':[{'finish_reason':'stop','message':{'content':''}}]},
            {'choices':[{'finish_reason':'stop','message':{'content':None,'reasoning_content':'思考'}}]},
        ):
            response=Mock(status_code=200)
            response.json.return_value=payload
            with patch.object(llm.requests,'post',return_value=response):
                with self.assertRaises(RuntimeError) as err:
                    llm.chat({'provider':'deepseek','model':'deepseek-chat','base_url':'https://api.deepseek.com','api_key':'test-key'},[{'role':'user','content':'分析'}])
            self.assertIn('空内容', str(err.exception))

    def test_multipart_content_is_joined(self):
        response=self._ok([{'type':'text','text':'标题吸引力'}, {'type':'text','text':'：强'}])
        with patch.object(llm.requests,'post',return_value=response):
            self.assertEqual(llm.chat({'provider':'openai','model':'gpt-4o','base_url':'https://api.openai.com/v1','api_key':'test-key'},[{'role':'user','content':'分析'}]), '标题吸引力：强')

    def test_unknown_thinking_parameter_retries_without_it(self):
        bad=Mock(status_code=400, text='unknown parameter: thinking')
        with patch.object(llm.requests,'post',side_effect=[bad, self._ok('可用')]) as post:
            out=llm.chat({'provider':'deepseek','model':'deepseek-v4-flash','base_url':'https://api.deepseek.com','api_key':'test-key'},[{'role':'user','content':'测试'}])
        self.assertEqual(out,'可用')
        self.assertNotIn('thinking', post.call_args.kwargs['json'])


if __name__=='__main__':unittest.main()
