import unittest
from datetime import datetime
from pydantic import ValidationError
from fastapi.testclient import TestClient
from app.security import hash_password,verify_password,token_hash
from app.schemas import Booking,Payment,VisitService
from app.main import app,current_user,database


class UnitTests(unittest.TestCase):
    def test_password_hash_and_verification(self):
        a=hash_password('Correct-Pass-123')
        b=hash_password('Correct-Pass-123')
        self.assertNotEqual(a,b)
        self.assertTrue(verify_password('Correct-Pass-123',a))
        self.assertFalse(verify_password('incorrect',a))
        self.assertFalse(verify_password('password','broken'))

    def test_input_validation(self):
        with self.assertRaises(ValidationError):
            Booking(schedule_id=1,patient_id=1,starts_at='2026-12-15T09:00:00')
        with self.assertRaises(ValidationError):
            VisitService(service_id=1,quantity=0)
        with self.assertRaises(ValidationError):
            Payment(amount='10.001',method='card')

    def test_payment_needs_only_amount_and_method(self):
        payment=Payment(amount='2000.00',method='card')
        self.assertEqual(set(payment.model_dump()),{'amount','method'})
        with self.assertRaises(ValidationError):
            Payment(amount='2000.00',method='card',idempotency_key='unused')

    def test_openapi_has_business_contracts(self):
        spec=app.openapi()
        for path in ['/appointments','/appointments/{ident}/complete','/invoices/{ident}/pay','/patients/{ident}/history']:
            self.assertIn(path,spec['paths'])
        self.assertIn('security',spec['paths']['/invoices/{ident}/pay']['post'])

    def test_registrar_and_admin_cannot_read_medical_history(self):
        app.dependency_overrides[database]=lambda:None
        try:
            with TestClient(app) as client:
                for role in ('registrar','admin'):
                    app.dependency_overrides[current_user]=lambda role=role:{'id':1,'role':role}
                    response=client.get('/patients/1/history')
                    self.assertEqual(response.status_code,403)
                    response=client.get('/appointments/1/record')
                    self.assertEqual(response.status_code,403)
        finally:
            app.dependency_overrides.clear()


if __name__=='__main__': unittest.main()
