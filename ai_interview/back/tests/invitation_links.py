"""Stable invitation retrieval and candidate authentication, without a database."""
import sys
import hashlib
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from datetime import timedelta
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from django.conf import settings
settings.configure(SECRET_KEY='test-secret', INSTALLED_APPS=['accounts', 'interviews'],
                   AI_INTERVIEW_INVITATION_BASE_URL='https://example.test/candidate.html', USE_TZ=True)
import django
django.setup()
from django.utils import timezone
from interviews import candidate, views
from interviews.api import APIError


class InvitationLinks(unittest.TestCase):
    def setUp(self):
        self.raw = '1234abcd5678ef90'
        self.item = SimpleNamespace(id=42, invitation_token_hash=hashlib.sha256(self.raw.encode()).hexdigest(),
                                    status='waiting', invite_expires_at=timezone.now()+timedelta(days=1))
        self.query = MagicMock()
        self.query.filter.return_value.first.return_value = self.item
        self.query.filter.return_value.__getitem__.return_value = [self.item]

    def read(self):
        with patch.object(views, 'owned', return_value=self.query):
            response = views.invitation_read.__wrapped__(SimpleNamespace(), 42)
        self.assertEqual(response['Cache-Control'], 'no-store')
        return json.loads(response.content)['data']

    def lookup(self, code):
        with patch.object(candidate.Interview.objects, 'filter', return_value=self.query):
            return candidate.lookup({'code': code})

    def test_repeat_reads_are_stable_and_do_not_change_original(self):
        original = self.item.invitation_token_hash
        first = self.read()
        self.assertEqual(first, self.read())
        self.assertIs(self.lookup(first['invitation_code']), self.item)
        self.assertIs(self.lookup(self.raw), self.item)
        self.assertEqual(self.item.invitation_token_hash, original)

    def test_tampered_or_revoked_links_are_rejected(self):
        code = self.read()['invitation_code']
        with self.assertRaises(APIError): self.lookup(code+'x')
        self.item.invitation_token_hash = 'new-hash'
        with self.assertRaises(APIError): self.lookup(code)

    def test_expired_link_remains_expired(self):
        code = self.read()['invitation_code']
        self.item.invite_expires_at = timezone.now()-timedelta(seconds=1)
        with self.assertRaises(APIError) as error: self.lookup(code)
        self.assertEqual(error.exception.code, 'invitation_expired')

    def test_removed_rotation_method_is_rejected(self):
        response = views.invitation_read(SimpleNamespace(method='POST'), 42)
        self.assertEqual(response.status_code, 405)

    def test_missing_owned_interview_is_rejected(self):
        self.query.filter.return_value.first.return_value = None
        with self.assertRaises(APIError): self.read()

if __name__ == '__main__': unittest.main()
