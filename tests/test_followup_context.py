"""Follow-up evidence survives extraction omissions without new web access."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from answer_writer import compose_answer, evidence_registry
from chat_agent import analyze_chat
from conversation_context import remember_public_materials, remember_user_messages, followup_materials
from conversations import ConversationStore, HistoryError
from materials import Material
from model_profiles import Profile
from sessions import Sessions
from test_agent import client_with, extracted, finding, turn
from test_answer_writer import response
from test_chat import submit
from test_model_calculation_flow import response as calculation_response

URL = 'https://example.org/cancel'
TRIAL = 'During a free trial, cancelling switches your subscription to the free plan immediately.'
CONTENT = 'Your playlists and saved music remain available on the free plan. You can listen with ads.'
PAGE = {'status': 'complete', 'pages': [{'url': URL, 'title': 'Example cancellation', 'text': TRIAL + '\n' + CONTENT}]}
SELF_REPORT = '我目前是零元免费试用，现在取消会怎样？'
QUESTION = '那取消以后，我的歌单和已保存的音乐会怎样？我还能怎么听歌？'


def first_turn(**options):
    client = client_with(turn(service='Example', search_requested=True, focus='cancel'),
                         extracted(observations=[finding('entitlement_terms', TRIAL, TRIAL, 'W1')]))
    return submit(client, '帮我查 Example 的取消规则', web_search=Mock(return_value=deepcopy(PAGE)), **options)


class FollowupContextTest(unittest.TestCase):
    def test_model_followup_retains_public_cache_without_activating_legacy_cost_plan(self):
        price = '每月10元。'
        page = deepcopy(PAGE)
        page['pages'][0]['text'] += '\n' + price
        first = submit(client_with(turn(service='Example', search_requested=True, focus='cancel'),
                                   extracted(observations=[finding('entitlement_terms', TRIAL, TRIAL, 'W1')])),
                       '帮我查 Example 的取消规则', web_search=Mock(return_value=page), analysis_mode='model')
        first.context['calculation_requests'] = ['我准备使用三年']
        initial = turn(focus='cost', duration_intent='explicit', months=36, duration_quote='我准备使用三年',
                       observations=[finding('pricing_terms', price, price, 'H1_W1'),
                                     finding('policy_terms', CONTENT, CONTENT, 'H1_W1')])
        payload = json.loads(initial['output'][0]['content'][0]['text'])
        payload['calculation'] = {'invalid_legacy_plan': True}
        initial['output'][0]['content'][0]['text'] = json.dumps(payload)
        calculation = {'id': 'C1', 'label': '三年费用', 'purpose': '计划使用支出', 'unit': 'CNY',
                       'expression': 'monthly * months', 'assumptions': ['假设36个月内月价不变。'],
                       'inputs': [{'name': 'monthly', 'value': '10', 'unit': 'CNY', 'source_id': 'R1', 'quote': '每月10元'},
                                  {'name': 'months', 'value': '36', 'unit': 'month', 'source_id': 'user', 'quote': '我准备使用三年'}]}
        client = client_with(initial, calculation_response(calculations=[calculation]), calculation_response([
            {'text': '按每月10元且月价不变，三年共360元。', 'citations': ['R1', 'C1']}]))
        search = Mock(side_effect=AssertionError('cached follow-up must not search'))
        question = '我准备使用三年，费用一共多少？'
        result = submit(client, question, previous=first.context,
                        analysis_mode='model', web_search=search)
        self.assertEqual(result.context['analysis_mode'], 'model')
        self.assertEqual(result.context['months'], 36)
        self.assertNotIn('cost_plan', result.context)
        self.assertNotIn('cost_evidence', result.context)
        self.assertNotEqual(result.context.get('cost_engine'), 'model_plan_decimal')
        self.assertIsNone(result.answer['estimate'])
        self.assertTrue(result.context['public_materials'])
        self.assertIn(CONTENT, str(client.create.call_args.kwargs['input']))
        self.assertIn(CONTENT, str(evidence_registry(result.answer)))
        self.assertEqual(result.context['calculation_requests'], ['我准备使用三年'])
        reply = compose_answer(client, question, result.answer, result.context)
        self.assertEqual(reply['status'], 'complete')
        self.assertEqual(result.answer['calculations'][0]['result'], '360.00')
        self.assertEqual(client.create.call_count, 3)
        self.assertEqual(reply['sources']['R1']['url'], URL)
        self.assertEqual(reply['sources']['R1']['turn'], 1)
        search.assert_not_called()

    def test_omitted_public_passage_reaches_next_intake_and_verified_writer(self):
        first = first_turn()
        self.assertNotIn(CONTENT, str(first.context['observations']))
        original = deepcopy(first.context)
        second = submit(client_with(turn(focus='cancel')), SELF_REPORT, previous=first.context)
        search = Mock(side_effect=AssertionError('follow-up must not search'))
        client = client_with(turn(focus='cancel', observations=[finding('policy_terms', CONTENT, CONTENT, 'H1_W1')]))
        third = submit(client, QUESTION, previous=second.context, web_search=search)
        search.assert_not_called()
        self.assertEqual(client.create.call_count, 1)
        inputs = str(client.create.call_args.kwargs['input'])
        self.assertIn(CONTENT, inputs)
        self.assertIn(SELF_REPORT, inputs)
        self.assertEqual(first.context, original)
        registry = evidence_registry(third.answer)
        ref = next(ref for ref, entry in registry.items() if entry['source']['quote'] == CONTENT)
        self.assertEqual(registry[ref]['source']['url'], URL)
        self.assertEqual(registry[ref]['source']['turn'], 1)
        writer = client_with(response([{'text': '取消后歌单和已保存音乐仍会保留，可以继续伴随广告听歌。', 'citations': [ref]}]))
        self.assertEqual(compose_answer(writer, QUESTION, third.answer, third.context)['status'], 'complete')
        request = json.loads(writer.create.call_args.kwargs['input'][0]['content'][0]['text'])
        self.assertIn(SELF_REPORT, str(request['user_messages']))

    def test_public_reuse_still_requires_exact_quotes_and_cannot_verify_account(self):
        old = first_turn().context
        client = client_with(turn(observations=[
            finding('policy_terms', 'Playlists are deleted.', 'Playlists are deleted.', 'H1_W1'),
            finding('renewal_state', 'closed', TRIAL, 'H1_W1'),
        ]))
        result = submit(client, QUESTION, previous=old)
        self.assertEqual(result.context['observations'], old['observations'])
        self.assertTrue(any(d['reason'] == '公开网页不能证明个人账户状态' for d in result.answer['diagnostics']))

    def test_explicit_and_model_detected_task_changes_clear_cached_materials(self):
        old = first_turn().context
        for options, plan in [({'update_kind': 'new_task'}, {}), ({'scope': {'service': 'Another'}}, {'service': 'Another'}), ({}, {'same_subscription': False})]:
            with self.subTest(options=options, plan=plan):
                client = client_with(turn(**plan, observations=[finding('policy_terms', CONTENT, CONTENT, 'H1_W1')]))
                result = submit(client, '现在讨论 Another', previous=old, **options)
                self.assertEqual(result.context['public_materials'], [])
                self.assertEqual(result.context['observations'], [])
                self.assertNotIn('帮我查 Example', str(result.context['user_messages']))
                if options:
                    self.assertNotIn(CONTENT, str(client.create.call_args.kwargs['input']))

    def test_preview_restoration_and_deletion_include_the_same_cached_materials(self):
        with tempfile.TemporaryDirectory() as directory:
            history = ConversationStore(Path(directory) / 'history.sqlite3')
            history.initialize()
            sessions = Sessions(history)
            profile = Profile('fake', 'Fake', 'https://example.org', 'fake', auth='none')
            identifier = 'c' * 32
            data = {'conversation_id': identifier, 'revision': 0, 'after_turn': 0, 'message': '帮我查 Example 的取消规则'}
            preview = sessions.preview(data, profile)
            draft = sessions.consume({'preview_id': preview['preview_id'], 'consent': True}, profile)
            sessions.append(draft, first_turn(), profile.label)
            sessions = Sessions(history)
            preview = sessions.preview({**data, 'revision': 1, 'after_turn': 1, 'message': QUESTION}, profile)
            self.assertIn(CONTENT, str(preview['content']))
            draft = sessions.consume({'preview_id': preview['preview_id'], 'consent': True}, profile)
            client = client_with(turn(focus='cancel'))
            analyzed = analyze_chat({**draft['payload'], 'consent': True}, lambda: client,
                                    previous=draft['previous'], prepared_content=draft['content'])
            self.assertEqual(client.create.call_args.kwargs['input'][0]['content'], preview['content'])
            sessions.append(draft, analyzed, profile.label)
            sessions.end({'conversation_id': identifier, 'revision': 2}, delete=True)
            with self.assertRaises(HistoryError):
                Sessions(history).read(identifier)

    def test_user_history_is_bounded_and_never_cuts_a_qualifier(self):
        context = {}
        for n in range(8):
            context['user_messages'] = remember_user_messages(context, '用户自述' + str(n), n + 1, 'supplement')
        self.assertEqual([item['turn'] for item in context['user_messages']], [5, 6, 7, 8])
        self.assertEqual(remember_user_messages(context, 'a' * 12001 + '不是我的情况', 9, 'supplement'), [])
        for kind in ('result', 'correction'):
            self.assertEqual(remember_user_messages(context, '账户已更新', 9, kind), [])

    def test_cache_limits_and_distinct_source_versions(self):
        old = remember_public_materials({}, [Material('W1', 'Terms', 'web', CONTENT, url=URL, turn=1)])
        changed = Material('W1', 'Terms', 'web', 'Playlists are removed after cancellation.', url=URL, turn=2)
        kept = remember_public_materials({'public_materials': old}, [changed])
        self.assertEqual(len(kept), 2)
        self.assertEqual({m['id'] for m in kept}, {'H1_W1', 'H2_W1'})
        bulk = [Material(f'W{n}', 'Terms', 'web', str(n) * 10000, url=f'https://example.org/{n}', turn=3) for n in range(12)]
        kept = remember_public_materials({'public_materials': kept}, bulk)
        self.assertLessEqual(len(kept), 8)
        self.assertLessEqual(sum(len(m['content']) for m in kept), 60000)

    def test_late_content_policy_is_selected_for_a_followup(self):
        text = 'Cancellation instructions.\n' * 160 + CONTENT + '\n' + 'Billing information.\n' * 180
        old = remember_public_materials({}, [Material('W1', 'Terms', 'web', text, url=URL, turn=1)])
        selected = followup_materials({'public_materials': old, 'focus': 'cancel'}, QUESTION)
        self.assertIn(CONTENT, selected[0].content)
        self.assertLessEqual(len(selected[0].content), 3000)

    def test_old_context_without_new_fields_remains_readable(self):
        old = {'turn': 1, 'scope': {'service': 'Example'}, 'findings': [], 'observations': []}
        result = submit(client_with(turn()), '继续核对', previous=old)
        self.assertEqual(result.context['public_materials'], [])
        self.assertEqual(result.context['user_messages'], [{'turn': 2, 'text': '继续核对'}])


if __name__ == '__main__':
    unittest.main()
