import unittest
from fastapi.testclient import TestClient
from app.main import app, database


class FrontendTests(unittest.TestCase):
    def tearDown(self):
        app.dependency_overrides.clear()

    def test_workspace_and_assets_do_not_need_a_database(self):
        def no_database():
            raise AssertionError('Static UI must not connect to PostgreSQL')
        app.dependency_overrides[database] = no_database
        with TestClient(app) as client:
            response=client.get('/')
            self.assertEqual(response.status_code,200)
            self.assertIn('text/html',response.headers['content-type'])
            self.assertIn('Вход в систему',response.text)
            self.assertEqual(client.get('/assets/style.css').status_code,200)
            self.assertEqual(client.get('/assets/app.js').status_code,200)
            self.assertEqual(client.get('/assets/.env').status_code,404)
            self.assertEqual(client.get('/assets/%2e%2e/%2e%2e/.env').status_code,404)

    def test_ui_options_requires_authentication(self):
        app.dependency_overrides[database] = lambda: None
        with TestClient(app) as client:
            self.assertEqual(client.get('/ui/options').status_code,401)


if __name__=='__main__': unittest.main()
