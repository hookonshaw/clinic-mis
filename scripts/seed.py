"""Deterministic synthetic history. Owner-only, refuses a nonempty clinical database.
Historical loading temporarily disables only workflow triggers inside one transaction;
FK/CHECK/UNIQUE/EXCLUDE and deferred completion constraints remain enabled.
"""
import argparse
import math
import os
from app.db import connect
from app.security import hash_password


def seed(count=1200):
    if count < 1000:
        raise ValueError('Use at least 1000 appointments')
    admin_password = os.environ.get('ADMIN_PASSWORD', '')
    demo_password = os.environ.get('DEMO_PASSWORD', '')
    admin_hash = hash_password(admin_password)
    demo_hash = hash_password(demo_password)
    with connect() as db:
        db.execute("SET statement_timeout='0'")
        db.execute('SELECT clinic.clinic_lock()')
        if db.execute('SELECT 1 FROM appointments LIMIT 1').fetchone():
            raise RuntimeError('Database already has appointments; seed requires an empty clinical database')
        admin = db.execute("INSERT INTO users(login,password_hash,full_name,role) VALUES(%s,%s,'Администратор','admin') RETURNING id",
                           (os.environ.get('ADMIN_LOGIN','admin'),admin_hash)).fetchone()['id']
        db.execute("SELECT set_config('clinic.actor_id',%s,true)",(str(admin),))
        db.execute("INSERT INTO users(login,password_hash,full_name,role) VALUES('registrar',%s,'Регистратор','registrar')",(demo_hash,))
        db.execute('CREATE TEMP TABLE seed_doctors(n integer,doctor_id integer,office_id integer,service_id integer,user_id integer) ON COMMIT DROP')
        names = ['Терапия','Кардиология','Неврология']
        specialties = [db.execute('INSERT INTO specialties(name) VALUES(%s) RETURNING id',(name,)).fetchone()['id'] for name in names]
        surnames = ['Иванов','Петрова','Смирнов','Кузнецова','Соколов','Попова']
        for n in range(1,7):
            uid = db.execute("INSERT INTO users(login,password_hash,full_name,role) VALUES(%s,%s,%s,'doctor') RETURNING id",
                             (f'doctor{n}',demo_hash,f'{surnames[n-1]} Врач {n}')).fetchone()['id']
            did = db.execute('INSERT INTO doctors(user_id,specialty_id) VALUES(%s,%s) RETURNING id',(uid,specialties[(n-1)%3])).fetchone()['id']
            oid = db.execute('INSERT INTO offices(number,floor) VALUES(%s,1) RETURNING id',(str(100+n),)).fetchone()['id']
            sid = db.execute('INSERT INTO services(code,name,current_price) VALUES(%s,%s,%s) RETURNING id',
                             (f'CONS-{n}',f'Консультация врача {n}',1500+250*n)).fetchone()['id']
            db.execute('INSERT INTO specialty_services VALUES(%s,%s)',(specialties[(n-1)%3],sid))
            db.execute('INSERT INTO seed_doctors VALUES(%s,%s,%s,%s,%s)',(n,did,oid,sid,uid))
        db.execute("INSERT INTO diseases(code,name) VALUES ('DEMO-01','Учебный диагноз 1'),('DEMO-02','Учебный диагноз 2')")
        db.execute("INSERT INTO patients(full_name,date_of_birth,phone) SELECT "
                   "(ARRAY['Иванов','Петров','Смирнов','Кузнецов','Соколов'])[(g-1)%5+1]||' Пациент '||g, "
                   "date '1960-01-01'+((g*137)%16000),'+7999'||lpad(g::text,7,'0') FROM generate_series(1,300) g")
        # Import historical outcomes, which could not be created by today's live booking endpoint.
        db.execute('ALTER TABLE appointments DISABLE TRIGGER guard_appointment')
        db.execute('ALTER TABLE medical_records DISABLE TRIGGER guard_record')
        db.execute('ALTER TABLE diagnoses DISABLE TRIGGER guard_diagnosis')
        db.execute('ALTER TABLE appointment_services DISABLE TRIGGER guard_service')
        days = math.ceil(count/108)+30
        db.execute('CREATE TEMP TABLE seed_schedules ON COMMIT DROP AS '
                   "SELECT g AS n,d.doctor_id,d.office_id,d.service_id,d.user_id,current_date-%s+((g-1)/6) AS day FROM generate_series(1,%s) g "
                   'JOIN seed_doctors d ON d.n=(g-1)%%6+1',(days,math.ceil(count/18)))
        db.execute("INSERT INTO doctor_schedules(doctor_id,office_id,starts_at,ends_at) "
                   "SELECT doctor_id,office_id,day+time '09:00',day+time '15:00' FROM seed_schedules ORDER BY n")
        db.execute("INSERT INTO appointments(schedule_id,patient_id,starts_at,ends_at,status,actual_started_at,actual_completed_at,cancellation_reason,created_at) "
                   "SELECT s.id,p.id,t,t+interval '20 minutes',CASE WHEN g%%10=0 THEN 'cancelled' WHEN g%%10=1 THEN 'no_show' ELSE 'completed' END, "
                   "CASE WHEN g%%10 NOT IN (0,1) THEN t END,CASE WHEN g%%10 NOT IN (0,1) THEN t+interval '18 minutes' END, "
                   "CASE WHEN g%%10=0 THEN 'Пациент отменил запись' END,t-interval '2 days' "
                   "FROM generate_series(1,%s) g JOIN seed_schedules m ON m.n=(g-1)/18+1 "
                   "JOIN doctor_schedules s ON s.doctor_id=m.doctor_id AND s.starts_at=m.day+time '09:00' "
                   "JOIN patients p ON p.phone='+7999'||lpad(((g-1)%%300+1)::text,7,'0') "
                   "CROSS JOIN LATERAL (SELECT s.starts_at+((g-1)%%18)*interval '20 minutes' AS t) x ORDER BY g",(count,))
        db.execute("INSERT INTO medical_records(appointment_id,complaints,conclusion,recommendations,created_at,updated_at) "
                   "SELECT id,'Учебные жалобы','Учебное заключение','Плановое наблюдение',actual_started_at,actual_completed_at FROM appointments WHERE status='completed'")
        db.execute('INSERT INTO diagnoses(medical_record_id,disease_id,is_primary) '
                   'SELECT m.id,(SELECT min(id) FROM diseases),true FROM medical_records m')
        db.execute('INSERT INTO appointment_services(appointment_id,service_id,quantity,unit_price) '
                   'SELECT a.id,d.service_id,1,v.current_price FROM appointments a '
                   'JOIN doctor_schedules s ON s.id=a.schedule_id JOIN seed_doctors d ON d.doctor_id=s.doctor_id '
                   "JOIN services v ON v.id=d.service_id WHERE a.status='completed'")
        db.execute("INSERT INTO invoices(appointment_id,invoice_number,total_amount,issued_at) "
                   "SELECT a.id,'INV-'||a.id,x.unit_price,a.actual_completed_at FROM appointments a "
                   'JOIN appointment_services x ON x.appointment_id=a.id')
        db.execute("INSERT INTO payments(invoice_id,amount,method,created_by,paid_at) "
                   "SELECT id,total_amount,CASE WHEN id%%2=0 THEN 'card' ELSE 'cash' END, "
                   "%s,issued_at+interval '5 minutes' FROM invoices WHERE id%%7<>0",(admin,))
        # Validate all imported history before restoring workflow triggers.
        db.execute('SET CONSTRAINTS ALL IMMEDIATE')
        for table,trigger in [('appointments','guard_appointment'),('medical_records','guard_record'),('diagnoses','guard_diagnosis'),('appointment_services','guard_service')]:
            db.execute(f'ALTER TABLE {table} ENABLE TRIGGER {trigger}')
        # Open future schedules for live demonstrations, no historical workflow bypass remains.
        db.execute("INSERT INTO doctor_schedules(doctor_id,office_id,starts_at,ends_at) "
                   "SELECT doctor_id,office_id,current_date+1+time '09:00',current_date+1+time '15:00' FROM seed_doctors")
        db.execute('SELECT clinic.refresh_reports()')
        db.execute('ANALYZE')
    print(f'Created {count} historical appointments, 300 patients, 6 doctors and tomorrow schedules')


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--appointments',type=int,default=1200)
    seed(parser.parse_args().appointments)
