import ast
import hashlib
import json
import re
import types
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import Mock
from uuid import NAMESPACE_URL, UUID, uuid5

ROOT = Path(__file__).resolve().parents[1]
REVIEWERS = sorted(
    path for path in ROOT.glob('**/agent_conversation.py')
    if 'github-pr-reviewer' in str(path)
)
def load_function(path, name, namespace):
    tree = ast.parse(path.read_text())
    functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name]
    assert len(functions) == 1, (path, name)
    module = ast.fix_missing_locations(ast.Module(body=[functions[0]], type_ignores=[]))
    exec(compile(module, str(path), 'exec'), namespace)
    return namespace[name]


class Response:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self):
        return json.dumps(self.body).encode()


class ReviewerReliabilityTests(unittest.TestCase):
    def test_archived_subject_rotates_without_losing_dedupe_key(self):
        for path in REVIEWERS:
            with self.subTest(path=path):
                store = {}
                created = []
                initial = uuid5(NAMESPACE_URL, 'automation:repo:pr:1')
                key = f'agent-conversation-{initial}'
                store[key] = {'conversation_id': str(initial), 'delivery': 'sha1', 'head': 'sha1'}

                class Conversation:
                    state = types.SimpleNamespace(execution_status='running')

                    def __init__(self, id):
                        self.id = id

                    def update_secrets(self, secrets):
                        pass

                    def close(self):
                        pass

                class HTTPStatusError(Exception):
                    def __init__(self, status_code):
                        self.response = types.SimpleNamespace(status_code=status_code)

                class Remote:
                    @staticmethod
                    def attach(workspace, id, visualizer):
                        if id != initial and not created:
                            raise HTTPStatusError(404)
                        return Conversation(id)

                    @staticmethod
                    def create(workspace, request, visualizer):
                        created.append(request)
                        return Conversation(request.conversation_id)

                def archived(url, key, id):
                    return id == initial

                namespace = {
                    'uuid5': uuid5, 'UUID': UUID, 'NAMESPACE_URL': NAMESPACE_URL,
                    '_CONVERSATION_KEY_PREFIX': 'agent-conversation-',
                    '_kv_request': lambda key, method, value=None: (
                        store.get(key) if method == 'GET' else store.__setitem__(key, value)
                    ),
                    '_runtime_archived': archived, 'RemoteConversation': Remote,
                    'httpx': types.SimpleNamespace(HTTPStatusError=HTTPStatusError),
                    'ConversationExecutionStatus': types.SimpleNamespace(RUNNING='running', IDLE='idle', PAUSED='paused', ERROR='error'),
                    'LocalWorkspace': lambda **kwargs: kwargs,
                    'StartConversationRequest': lambda **kwargs: types.SimpleNamespace(**kwargs),
                    'SendMessageRequest': lambda **kwargs: kwargs,
                    'TextContent': lambda **kwargs: kwargs,
                    'automation_conversation_kwargs': lambda **kwargs: {},
                }
                deliver = load_function(path, 'deliver', namespace)
                dispatcher = types.SimpleNamespace(automation_id='automation', _workspace=object(),
                    agent_url='http://agent', api_key='key', profile_id=UUID(int=1), _secrets={})
                dispatcher._deliver_once = types.MethodType(load_function(path, '_deliver_once', namespace), dispatcher)
                result = deliver(dispatcher, 'repo:pr:1', 'sha1', 'review', head='sha1')
                replacement = uuid5(NAMESPACE_URL, f'{initial}:replacement')
                self.assertEqual(result['conversation_id'], str(replacement))
                self.assertEqual(result['disposition'], 'created')
                self.assertEqual(store[key]['conversation_id'], str(replacement))
                self.assertFalse(hasattr(created[0], "max_iterations"))
                again = deliver(dispatcher, 'repo:pr:1', 'sha1', 'review', head='sha1')
                self.assertEqual(again['disposition'], 'in_progress')
                self.assertEqual(len(created), 1)

    def test_410_during_secret_update_rotates_runtime(self):
        path = ROOT / 'plugins/github-pr-reviewer/scripts/agent_conversation.py'
        initial = uuid5(NAMESPACE_URL, 'automation:repo:pr:1')
        store = {f'agent-conversation-{initial}': {
            'conversation_id': str(initial), 'delivery': 'sha1', 'head': 'sha1',
        }}

        class HTTPStatusError(Exception):
            def __init__(self, code):
                self.response = types.SimpleNamespace(status_code=code)

        class Conversation:
            state = types.SimpleNamespace(execution_status='running')

            def __init__(self, id):
                self.id = id

            def update_secrets(self, secrets):
                if self.id == initial:
                    raise HTTPStatusError(410)

            def close(self):
                pass

        class Remote:
            @staticmethod
            def attach(workspace, id, visualizer):
                if id != initial:
                    raise HTTPStatusError(404)
                return Conversation(id)

            @staticmethod
            def create(workspace, request, visualizer):
                return Conversation(request.conversation_id)

        namespace = {
            'uuid5': uuid5, 'UUID': UUID, 'NAMESPACE_URL': NAMESPACE_URL,
            '_CONVERSATION_KEY_PREFIX': 'agent-conversation-',
            '_kv_request': lambda key, method, value=None: (
                store.get(key) if method == 'GET' else store.__setitem__(key, value)
            ),
            '_runtime_archived': lambda *args: False, 'RemoteConversation': Remote,
            'httpx': types.SimpleNamespace(HTTPStatusError=HTTPStatusError),
            'ConversationExecutionStatus': types.SimpleNamespace(RUNNING='running', IDLE='idle', PAUSED='paused', ERROR='error'),
            'LocalWorkspace': lambda **kwargs: kwargs,
            'StartConversationRequest': lambda **kwargs: types.SimpleNamespace(**kwargs),
            'SendMessageRequest': lambda **kwargs: kwargs,
            'TextContent': lambda **kwargs: kwargs,
            'automation_conversation_kwargs': lambda **kwargs: {},
        }
        deliver = load_function(path, 'deliver', namespace)
        dispatcher = types.SimpleNamespace(automation_id='automation', _workspace=object(),
            agent_url='http://agent', api_key='key', profile_id=UUID(int=1), _secrets={})
        dispatcher._deliver_once = types.MethodType(load_function(path, '_deliver_once', namespace), dispatcher)
        result = deliver(dispatcher, 'repo:pr:1', 'sha1', 'review', head='sha1')
        self.assertEqual(result['disposition'], 'created')
        self.assertEqual(result['conversation_id'], str(uuid5(NAMESPACE_URL, f'{initial}:replacement')))


    def test_runtime_preflight_recognizes_archived_history(self):
        for path in REVIEWERS:
            with self.subTest(path=path):
                class Url:
                    def __init__(self, can_resume):
                        self.can_resume = can_resume

                    def __call__(self, request, timeout):
                        self.assert_timeout(timeout)
                        return Response({'can_resume': self.can_resume})

                    @staticmethod
                    def assert_timeout(timeout):
                        assert timeout == 15

                for can_resume in (True, False):
                    namespace = {'Request': urllib.request.Request, 'urlopen': Url(can_resume),
                        'json': json, 'HTTPError': urllib.error.HTTPError, 'UUID': UUID}
                    check = load_function(path, '_runtime_archived', namespace)
                    self.assertEqual(check('http://agent', 'key', UUID(int=1)), not can_resume)


class IssueTriageReliabilityTests(unittest.TestCase):
    def test_discovery_issues_skip_both_triage_workers(self):
        workers = [
            'plugins/issue-triage/scripts/worker.py',
            'automations/issue-triage-multi-repo-openhands-software-agent-sdk/tarball/worker.py',
        ]
        cases = [
            (f'### Details\n\n<!-- automation-improvement-{kind}: scope -->\n', [], True)
            for kind in ('backlog', 'epic', 'topic', 'triage')
        ] + [
            ('### Details\r\n\r\n<!-- automation-improvement-topic: scope -->\r\n', [], True),
            ('Ordinary issue', [{'name': 'automation-improvement'}], True),
            ('Ordinary issue\n<!-- automation-improvement-finding: id -->', [], False),
            ('Ordinary issue', [], False),
        ]
        for path in workers:
            submit = load_function(ROOT / path, '_submit', {
                're': re,
                'hashlib': hashlib,
                'json': json,
                'READINESS_CHECK_MARKER': '<!-- issue-readiness-check -->',
                'TRIAGE_FORMAT_VERSION': 2,
                'author_body': lambda body: body,
                'print': Mock(),
            })
            for body, labels, skipped in cases:
                with self.subTest(path=path, body=body, labels=labels):
                    deliver = Mock(return_value={
                        'disposition': 'created', 'conversation_id': 'id',
                    })
                    triage = types.SimpleNamespace(
                        gh_pages=Mock(return_value=[]),
                        repository='Example/source',
                        dispatcher=types.SimpleNamespace(deliver=deliver),
                        _prompt=Mock(),
                    )
                    issue = {'number': 1, 'title': 'A bug', 'body': body, 'labels': labels}
                    submit(triage, 12, issue, [])
                    if skipped:
                        triage.gh_pages.assert_not_called()
                        deliver.assert_not_called()
                    else:
                        triage.gh_pages.assert_called_once_with('/issues/1/comments')
                        deliver.assert_called_once()


if __name__ == '__main__':
    unittest.main()
