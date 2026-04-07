from django.test import TestCase
from django.urls import reverse
from unittest.mock import patch
from app.models import Node
from app.forms import NodeForm

class NodeMutualHandshakeTests(TestCase):
    def setUp(self):
        self.node_data = {
            'host': 'https://remote-node.com/api/',
            'username': 'remotenode',
            'password': 'testpass123',
        }

    @patch('app.forms.requests.get')
    def test_add_authors_sets_is_mutual_false_on_403(self, mock_get):
        # simulate remote node returning 403
        mock_get.return_value.status_code = 403
        form = NodeForm(data=self.node_data)
        self.assertTrue(form.is_valid())
        node = form.save()
        success, msg = form.add_authors(self.node_data['host'], self.node_data['username'], self.node_data['password'])
        node.refresh_from_db()
        self.assertFalse(success)
        self.assertIn('Waiting for other node', msg)
        self.assertFalse(node.is_mutual)

    @patch('app.forms.requests.get')
    def test_add_authors_sets_is_mutual_true_on_200(self, mock_get):
        # simulate remote node returning 200 with authors
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {'authors': []}
        form = NodeForm(data=self.node_data)
        self.assertTrue(form.is_valid())
        node = form.save()
        success, msg = form.add_authors(self.node_data['host'], self.node_data['username'], self.node_data['password'])
        node.refresh_from_db()
        self.assertTrue(success)
        self.assertTrue(node.is_mutual)
        self.assertIn('Mutual connection established', msg)

    @patch('app.forms.requests.get')
    def test_add_authors_sets_is_mutual_false_on_non_200_403(self, mock_get):
        # simulate remote node returning 500
        mock_get.return_value.status_code = 500
        form = NodeForm(data=self.node_data)
        self.assertTrue(form.is_valid())
        node = form.save()
        success, msg = form.add_authors(self.node_data['host'], self.node_data['username'], self.node_data['password'])
        node.refresh_from_db()
        self.assertFalse(success)
        self.assertFalse(node.is_mutual)
        self.assertIn('Unable to connect to node', msg)
