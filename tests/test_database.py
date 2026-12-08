"""Integration tests use a dedicated database whose name ends with _test.
Never point TEST_DATABASE_URL at a real database: clinic schema is recreated.
"""
import concurrent.futures
from datetime import datetime,timedelta,timezone
from decimal import Decimal
import os
from pathlib import Path
import threading
import unittest
import psycopg2
from psycopg2.extras import Json
from app.db import connect
from app.security import hash_password

ROOT=Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.environ.get('TEST_DATABASE_URL'),'Set TEST_DATABASE_URL to run PostgreSQL integration tests')
class DatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.previous_url=os.environ.get('DATABASE_URL')
        os.environ['DATABASE_URL']=os.environ['TEST_DATABASE_URL']
        with connect() as db:
            name=db.execute('SELECT current_database() AS name').fetchone()['name']
            if not name.endswith('_test'):
                raise RuntimeError('Refusing to reset a database not ending in _test')
            db.execute('DROP SCHEMA IF EXISTS clinic CASCADE')
            for p in sorted((ROOT/'migrations').glob('*.sql')):
                db.execute(p.read_text())

    @classmethod
    def tearDownClass(cls):
        if cls.previous_url is None: os.environ.pop('DATABASE_URL',None)
        else: os.environ['DATABASE_URL']=cls.previous_url

    def setUp(self):
        with connect() as db:
            db.execute('TRUNCATE clinic.users,clinic.specialties,clinic.offices,clinic.patients,clinic.services,clinic.diseases RESTART IDENTITY CASCADE')
            self.admin=db.execute("INSERT INTO users(login,password_hash,full_name,role) VALUES('admin',%s,'Admin','admin') RETURNING id",(hash_password('test-password-123'),)).fetchone()['id']
            self.doctor_user=db.execute("INSERT INTO users(login,password_hash,full_name,role) VALUES('doctor','unused','Doctor','doctor') RETURNING id").fetchone()['id']
            self.other_user=db.execute("INSERT INTO users(login,password_hash,full_name,role) VALUES('other','unused','Other','doctor') RETURNING id").fetchone()['id']
            sid=db.execute("INSERT INTO specialties(name) VALUES('Терапия') RETURNING id").fetchone()['id']
            self.doctor=db.execute('INSERT INTO doctors(user_id,specialty_id) VALUES(%s,%s) RETURNING id',(self.doctor_user,sid)).fetchone()['id']
            self.office=db.execute("INSERT INTO offices(number,floor) VALUES('101',1) RETURNING id").fetchone()['id']
            self.service=db.execute("INSERT INTO services(code,name,current_price) VALUES('CONS','Консультация',2000) RETURNING id").fetchone()['id']
            db.execute('INSERT INTO specialty_services VALUES(%s,%s)',(sid,self.service))
            self.disease=db.execute("INSERT INTO diseases(code,name) VALUES('DEMO','Учебный диагноз') RETURNING id").fetchone()['id']
            self.patient=db.execute("INSERT INTO patients(full_name,date_of_birth,phone) VALUES('Пациент','1990-01-01','123') RETURNING id").fetchone()['id']
            self.patient2=db.execute("INSERT INTO patients(full_name,date_of_birth,phone) VALUES('Пациент 2','1991-01-01','123') RETURNING id").fetchone()['id']
            self.start=datetime.now(timezone.utc)+timedelta(minutes=10)
            self.schedule=db.execute('INSERT INTO doctor_schedules(doctor_id,office_id,starts_at,ends_at) VALUES(%s,%s,%s,%s) RETURNING id',
                                     (self.doctor,self.office,self.start,self.start+timedelta(hours=2))).fetchone()['id']

    def call(self,action,payload,actor=None):
        with connect() as db:
            db.execute("SELECT set_config('clinic.actor_id',%s,true)",(str(actor or self.admin),))
            return db.execute('SELECT clinic.execute(%s,%s) AS result',(action,Json(payload))).fetchone()['result']

    def book(self,patient=None,start=None):
        return self.call('appointment.book',{'schedule_id':self.schedule,'patient_id':patient or self.patient,'starts_at':(start or self.start).isoformat()})

    def begin_current_visit(self):
        a=self.book()
        # The test clock fixture moves a valid future booking into the current slot.
        # Only the owner test fixture bypasses chronological workflow guards.
        now=datetime.now(timezone.utc)-timedelta(minutes=1)
        with connect() as db:
            db.execute('ALTER TABLE appointments DISABLE TRIGGER guard_appointment')
            db.execute('ALTER TABLE doctor_schedules DISABLE TRIGGER guard_schedule')
            db.execute('UPDATE doctor_schedules SET starts_at=%s,ends_at=%s WHERE id=%s',(now,now+timedelta(hours=2),self.schedule))
            db.execute("UPDATE appointments SET starts_at=%s,ends_at=%s WHERE id=%s",(now,now+timedelta(minutes=20),a['id']))
            # Run queued constraint checks before changing trigger state.
            db.execute('SET CONSTRAINTS ALL IMMEDIATE')
            db.execute('ALTER TABLE appointments ENABLE TRIGGER guard_appointment')
            db.execute('ALTER TABLE doctor_schedules ENABLE TRIGGER guard_schedule')
        self.start=now
        self.call('appointment.start',{'appointment_id':a['id']},self.doctor_user)
        return a['id']

    def fill(self,aid):
        self.call('record.save',{'appointment_id':aid,'complaints':'Жалобы','conclusion':'Заключение'},self.doctor_user)
        self.call('diagnosis.add',{'appointment_id':aid,'disease_id':self.disease,'is_primary':True},self.doctor_user)
        self.call('service.add',{'appointment_id':aid,'service_id':self.service,'quantity':1},self.doctor_user)

    def completed(self):
        aid=self.begin_current_visit(); self.fill(aid)
        self.call('appointment.complete',{'appointment_id':aid},self.doctor_user)
        with connect() as db:
            return db.execute('SELECT * FROM invoices WHERE appointment_id=%s',(aid,)).fetchone()

    def test_booking_constraints(self):
        self.book()
        with self.assertRaises(psycopg2.errors.ExclusionViolation): self.book(self.patient2)
        with self.assertRaises(psycopg2.errors.CheckViolation): self.book(self.patient2,self.start+timedelta(minutes=1))
        with self.assertRaises(psycopg2.errors.CheckViolation): self.book(self.patient2,self.start+timedelta(hours=2))

    def test_atomic_completion_and_immutable_protocol(self):
        aid=self.begin_current_visit()
        self.call('service.add',{'appointment_id':aid,'service_id':self.service,'quantity':1},self.doctor_user)
        with self.assertRaises(psycopg2.errors.CheckViolation):
            self.call('appointment.complete',{'appointment_id':aid},self.doctor_user)
        with connect() as db:
            self.assertEqual(db.execute('SELECT status FROM appointments WHERE id=%s',(aid,)).fetchone()['status'],'in_progress')
            self.assertIsNone(db.execute('SELECT id FROM invoices WHERE appointment_id=%s',(aid,)).fetchone())
        self.fill(aid)
        self.call('appointment.complete',{'appointment_id':aid},self.doctor_user)
        with self.assertRaises(psycopg2.errors.CheckViolation):
            self.call('record.save',{'appointment_id':aid,'complaints':'Изменение'},self.doctor_user)

    def test_full_payment_and_duplicate_rejected(self):
        invoice=self.completed()
        wrong={'invoice_id':invoice['id'],'amount':1000,'method':'card'}
        with self.assertRaises(psycopg2.errors.CheckViolation): self.call('invoice.pay',wrong)
        with connect() as db:
            self.assertEqual(db.execute('SELECT status FROM invoices WHERE id=%s',(invoice['id'],)).fetchone()['status'],'unpaid')
            self.assertEqual(db.execute('SELECT count(*) AS n FROM payments').fetchone()['n'],0)
        payload={**wrong,'amount':2000}
        self.call('invoice.pay',payload)
        with self.assertRaises(psycopg2.errors.UniqueViolation): self.call('invoice.pay',payload)
        with connect() as db:
            self.assertEqual(db.execute('SELECT count(*) AS n FROM payments').fetchone()['n'],1)
            self.assertEqual(db.execute('SELECT status FROM invoices WHERE id=%s',(invoice['id'],)).fetchone()['status'],'paid')

    def test_debt_does_not_block_booking_move_or_start(self):
        invoice=self.completed()
        second=self.book(start=self.start+timedelta(minutes=40))
        moved=self.start+timedelta(minutes=60)
        self.call('appointment.move',{'appointment_id':second['id'],'schedule_id':self.schedule,
                                    'starts_at':moved.isoformat(),'reason':'Просьба пациента'})
        # Move the first visit back in history to free the current slot for the second.
        # The owner-only fixture preserves the original 20-minute grid.
        now=self.start
        with connect() as db:
            db.execute('ALTER TABLE appointments DISABLE TRIGGER guard_appointment')
            db.execute('ALTER TABLE doctor_schedules DISABLE TRIGGER guard_schedule')
            db.execute("UPDATE appointments SET starts_at=starts_at-interval '2 hours', "
                       "ends_at=ends_at-interval '2 hours', "
                       "actual_started_at=actual_started_at-interval '2 hours', "
                       "actual_completed_at=actual_completed_at-interval '2 hours' WHERE id=%s",
                       (invoice['appointment_id'],))
            db.execute('UPDATE doctor_schedules SET starts_at=%s,ends_at=%s WHERE id=%s',
                       (now-timedelta(hours=2),now+timedelta(hours=2),self.schedule))
            db.execute('UPDATE appointments SET starts_at=%s,ends_at=%s WHERE id=%s',
                       (now,now+timedelta(minutes=20),second['id']))
            # Run queued constraint checks before changing trigger state.
            db.execute('SET CONSTRAINTS ALL IMMEDIATE')
            db.execute('ALTER TABLE appointments ENABLE TRIGGER guard_appointment')
            db.execute('ALTER TABLE doctor_schedules ENABLE TRIGGER guard_schedule')
        self.assertEqual(self.call('appointment.start',{'appointment_id':second['id']},self.doctor_user)['status'],'in_progress')
        with connect() as db:
            self.assertEqual(db.execute('SELECT status FROM invoices WHERE id=%s',(invoice['id'],)).fetchone()['status'],'unpaid')

    def test_used_schedule_is_immutable_but_can_be_closed(self):
        self.call('schedule.update',{'id':self.schedule,'ends_at':(self.start+timedelta(hours=3)).isoformat()})
        aid=self.book()['id']
        for change in ({'ends_at':(self.start+timedelta(hours=4)).isoformat()},
                       {'starts_at':(self.start-timedelta(minutes=20)).isoformat()}):
            with self.assertRaises(psycopg2.errors.CheckViolation):
                self.call('schedule.update',{'id':self.schedule,**change})
        self.call('schedule.update',{'id':self.schedule,'is_open':False})
        with self.assertRaises(psycopg2.errors.CheckViolation):
            self.book(self.patient2,self.start+timedelta(minutes=20))
        self.call('appointment.cancel',{'appointment_id':aid,'reason':'Пациент отказался'})
        with self.assertRaises(psycopg2.errors.CheckViolation):
            self.call('schedule.update',{'id':self.schedule,'ends_at':(self.start+timedelta(hours=4)).isoformat()})

    def race(self,action,payloads):
        gate=threading.Barrier(2)
        def worker(payload):
            with connect() as db:
                db.execute("SELECT set_config('clinic.actor_id',%s,true)",(str(self.admin),))
                gate.wait(timeout=10)
                try:
                    row=db.execute('SELECT clinic.execute(%s,%s) AS result',(action,Json(payload))).fetchone()
                    db.commit()
                    return 'ok'
                except psycopg2.Error as exc:
                    db.rollback(); return exc.pgcode
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(worker,payloads))

    def test_concurrent_booking(self):
        payload={'schedule_id':self.schedule,'patient_id':self.patient,'starts_at':self.start.isoformat()}
        outcomes=self.race('appointment.book',[payload,{**payload,'patient_id':self.patient2}])
        self.assertCountEqual(outcomes,['ok','23P01'])
        with connect() as db: self.assertEqual(db.execute('SELECT count(*) AS n FROM appointments').fetchone()['n'],1)

    def test_concurrent_payment(self):
        invoice=self.completed()
        payload={'invoice_id':invoice['id'],'amount':2000,'method':'card'}
        outcomes=self.race('invoice.pay',[dict(payload) for _ in range(2)])
        self.assertCountEqual(outcomes,['ok','23505'])
        with connect() as db: self.assertEqual(db.execute('SELECT count(*) AS n FROM payments').fetchone()['n'],1)

    def test_other_doctor_cannot_change_visit(self):
        aid=self.begin_current_visit()
        with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
            self.call('record.save',{'appointment_id':aid,'complaints':'x'},self.other_user)

    def test_cancel_move_and_audit(self):
        aid=self.book()['id']
        moved=self.start+timedelta(minutes=20)
        self.call('appointment.move',{'appointment_id':aid,'schedule_id':self.schedule,'starts_at':moved.isoformat(),'reason':'Просьба пациента'})
        self.call('appointment.cancel',{'appointment_id':aid,'reason':'Отказ пациента'})
        with connect() as db:
            events=db.execute("SELECT * FROM audit_log WHERE entity_type='appointments' AND entity_id=%s ORDER BY id",(aid,)).fetchall()
            self.assertEqual(len(events),3)
            self.assertEqual(events[1]['reason'],'Просьба пациента')
        self.book(self.patient2,moved)

    def test_three_reports_on_known_data(self):
        invoice=self.completed()
        params={'from':self.start-timedelta(days=1),'to':self.start+timedelta(days=1),'limit':100,'offset':0}
        with connect() as db:
            debt=db.execute((ROOT/'sql/02_debt.sql').read_text(),params).fetchall()
            self.assertEqual(len(debt),1); self.assertEqual(debt[0]['debt'],Decimal('2000'))
            services=db.execute((ROOT/'sql/03_services.sql').read_text(),params).fetchall()
            self.assertEqual(services[0]['quantity'],1); self.assertEqual(services[0]['billed_amount'],Decimal('2000'))
            finance=db.execute((ROOT/'sql/07_monthly_finance.sql').read_text(),params).fetchall()
            self.assertEqual(sum(r['billed'] for r in finance),Decimal('2000'))
            self.assertEqual(sum(r['received'] for r in finance),0)
            for query in sorted((ROOT/'sql').glob('*.sql')):
                db.execute(query.read_text(),params).fetchall()

    def test_api_auth_crud_and_permissions(self):
        from fastapi.testclient import TestClient
        from app.main import app
        with TestClient(app) as client:
            self.assertEqual(client.get('/patients').status_code,401)
            response=client.post('/auth/login',json={'login':'admin','password':'test-password-123'})
            self.assertEqual(response.status_code,200)
            headers={'Authorization':'Bearer '+response.json()['access_token']}
            data={'full_name':'Новый пациент','date_of_birth':'1995-05-01','phone':'123','passport':'AB123'}
            created=client.post('/patients',json=data,headers=headers)
            self.assertEqual(created.status_code,200)
            pid=created.json()['id']
            self.assertEqual(client.post('/patients',json=data,headers=headers).status_code,409)
            self.assertEqual(client.patch(f'/patients/{pid}',json={'phone':'456'},headers=headers).status_code,200)
            self.assertEqual(client.get('/patients?search=Новый',headers=headers).json()[0]['phone'],'456')
            self.assertEqual(client.get(f'/patients/{pid}/history',headers=headers).status_code,403)
            self.assertNotIn('password_hash',client.get('/users',headers=headers).json()[0])
            self.assertEqual(client.delete(f'/patients/{pid}',headers=headers).status_code,200)
            self.assertEqual(client.post('/auth/logout',headers=headers).status_code,200)
            self.assertEqual(client.get('/auth/me',headers=headers).status_code,401)

    def test_additive_migration_preserves_patient(self):
        aid=self.book()['id']
        with connect() as db:
            # Rollback restores the current schema after exercising the actual additive migration.
            db.execute('DROP VIEW clinic.v_appointments')
            db.execute('ALTER TABLE clinic.appointments DROP COLUMN reason_for_visit')
            before=db.execute('SELECT * FROM patients WHERE id=%s',(self.patient,)).fetchone()
            original_visit=db.execute('SELECT * FROM appointments WHERE id=%s',(aid,)).fetchone()
            db.execute((ROOT/'migrations/002_visit_reason.sql').read_text())
            self.assertEqual(db.execute('SELECT * FROM patients WHERE id=%s',(self.patient,)).fetchone(),before)
            migrated_visit=db.execute('SELECT * FROM appointments WHERE id=%s',(aid,)).fetchone()
            self.assertIsNone(migrated_visit.pop('reason_for_visit'))
            self.assertEqual(migrated_visit,original_visit)
            self.assertIsNotNone(db.execute("SELECT 1 FROM information_schema.columns WHERE table_schema='clinic' "
                                           "AND table_name='appointments' AND column_name='reason_for_visit'").fetchone())
            db.rollback()

    def test_simplification_migration_preserves_payment(self):
        invoice=self.completed()
        self.call('invoice.pay',{'invoice_id':invoice['id'],'amount':2000,'method':'card'})
        with connect() as db:
            before=db.execute('SELECT * FROM payments').fetchall()
            before_invoice=db.execute('SELECT * FROM invoices').fetchall()
            # Restore the previous payment column and function definitions over real data.
            db.execute('ALTER TABLE payments ADD COLUMN idempotency_key uuid NOT NULL UNIQUE DEFAULT gen_random_uuid()')
            previous=(ROOT/'migrations/003_business.sql').read_text()
            start=previous.index('CREATE FUNCTION has_debt(')
            end=previous.index('$$;',previous.index('AS $$',start))+3
            db.execute(previous[start:end])
            for name in ('guard_schedule','guard_appointment','execute','guard_payment'):
                start=previous.index(f'CREATE FUNCTION {name}(')
                end=previous.index('END $$;',start)+len('END $$;')
                db.execute(previous[start:end].replace('CREATE FUNCTION','CREATE OR REPLACE FUNCTION',1))
            db.execute((ROOT/'migrations/005_simplify_workflow.sql').read_text())
            self.assertEqual(db.execute('SELECT * FROM payments').fetchall(),before)
            self.assertEqual(db.execute('SELECT * FROM invoices').fetchall(),before_invoice)
            self.assertIsNone(db.execute("SELECT 1 FROM information_schema.columns WHERE table_schema='clinic' "
                                        "AND table_name='payments' AND column_name='idempotency_key'").fetchone())
            db.rollback()

    def test_ui_options_limits_doctor_scope_and_omits_credentials(self):
        from fastapi.testclient import TestClient
        from app.main import app
        with connect() as db:
            specialty=db.execute('SELECT specialty_id FROM doctors WHERE id=%s',(self.doctor,)).fetchone()['specialty_id']
            db.execute('INSERT INTO doctors(user_id,specialty_id) VALUES(%s,%s)',(self.other_user,specialty))
            db.execute('UPDATE users SET password_hash=%s WHERE id=%s',
                       (hash_password('test-doctor-password'),self.doctor_user))
        with TestClient(app) as client:
            for login,password,count in [('admin','test-password-123',2),('doctor','test-doctor-password',1)]:
                token=client.post('/auth/login',json={'login':login,'password':password}).json()['access_token']
                response=client.get('/ui/options',headers={'Authorization':'Bearer '+token})
                self.assertEqual(response.status_code,200)
                data=response.json()
                self.assertEqual(len(data['doctors']),count)
                self.assertNotIn('password_hash',response.text)
                self.assertNotIn('auth_sessions',response.text)
                self.assertEqual(data['services'][0]['specialty_ids'],[specialty])
                if login=='doctor':
                    self.assertEqual(data['doctors'][0]['user_id'],self.doctor_user)


if __name__=='__main__': unittest.main()
