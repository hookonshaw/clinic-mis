SET search_path = clinic, public;

-- All mutations enter this lock BEFORE reading business state (READ COMMITTED).
-- For one clinic this deliberately prioritizes correctness over parallel writes.
CREATE FUNCTION clinic_lock() RETURNS void LANGUAGE sql VOLATILE
AS $$ SELECT pg_advisory_xact_lock(72401, 1) $$;
CREATE FUNCTION actor_id() RETURNS integer LANGUAGE sql STABLE
AS $$ SELECT nullif(current_setting('clinic.actor_id',true),'')::integer $$;
CREATE FUNCTION require_roles(VARIADIC allowed text[]) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
 IF NOT EXISTS (SELECT 1 FROM users WHERE id=actor_id() AND is_active AND role=ANY(allowed)) THEN
  RAISE EXCEPTION 'Недостаточно прав' USING ERRCODE='42501';
 END IF;
END $$;
CREATE FUNCTION has_debt(pid integer) RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT EXISTS (SELECT 1 FROM invoices i JOIN appointments a ON a.id=i.appointment_id
 WHERE a.patient_id=pid AND i.status='unpaid')
$$;
CREATE FUNCTION audit_changes() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 INSERT INTO audit_log(entity_type,entity_id,operation,old_data,new_data,actor_user_id,reason)
 VALUES(TG_TABLE_NAME,coalesce(NEW.id,OLD.id),TG_OP,
 CASE WHEN TG_OP<>'INSERT' THEN to_jsonb(OLD) END,
 CASE WHEN TG_OP<>'DELETE' THEN to_jsonb(NEW) END,actor_id(),
 nullif(current_setting('clinic.reason',true),''));
 RETURN coalesce(NEW,OLD);
END $$;
CREATE TRIGGER audit_appointments AFTER INSERT OR UPDATE OR DELETE ON appointments
 FOR EACH ROW EXECUTE FUNCTION audit_changes();
CREATE TRIGGER audit_schedules AFTER INSERT OR UPDATE OR DELETE ON doctor_schedules
 FOR EACH ROW EXECUTE FUNCTION audit_changes();
CREATE TRIGGER audit_invoices AFTER INSERT OR UPDATE OR DELETE ON invoices
 FOR EACH ROW EXECUTE FUNCTION audit_changes();

CREATE FUNCTION guard_schedule() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' THEN RETURN OLD; END IF;
 IF TG_OP='UPDATE' THEN
  IF (NEW.doctor_id,NEW.office_id) IS DISTINCT FROM (OLD.doctor_id,OLD.office_id)
   AND EXISTS(SELECT 1 FROM appointments WHERE schedule_id=OLD.id) THEN
   RAISE EXCEPTION 'Нельзя менять врача или кабинет использованного интервала' USING ERRCODE='23514';
  END IF;
  IF EXISTS(SELECT 1 FROM appointments WHERE schedule_id=OLD.id AND status<>'cancelled'
   AND (starts_at<NEW.starts_at OR ends_at>NEW.ends_at
    OR mod(extract(epoch FROM starts_at-NEW.starts_at),1200)<>0)) THEN
   RAISE EXCEPTION 'Изменение нарушает существующие записи' USING ERRCODE='23514';
  END IF;
 END IF;
 IF NOT EXISTS(SELECT 1 FROM doctors d JOIN users u ON u.id=d.user_id
  WHERE d.id=NEW.doctor_id AND u.is_active AND u.role='doctor') THEN
  RAISE EXCEPTION 'Врач неактивен' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER guard_schedule BEFORE INSERT OR UPDATE ON doctor_schedules
 FOR EACH ROW EXECUTE FUNCTION guard_schedule();

CREATE FUNCTION guard_appointment() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE s doctor_schedules; is_booking boolean; now_at timestamptz:=clock_timestamp();
BEGIN
 SELECT * INTO STRICT s FROM doctor_schedules WHERE id=NEW.schedule_id;
 is_booking := TG_OP='INSERT';
 IF TG_OP='UPDATE' THEN
  IF NEW.patient_id<>OLD.patient_id THEN
   RAISE EXCEPTION 'Пациента записи менять нельзя' USING ERRCODE='23514';
  END IF;
  IF OLD.status IN ('completed','cancelled','no_show') THEN
   RAISE EXCEPTION 'Запись уже закрыта' USING ERRCODE='23514';
  END IF;
  IF NEW.status<>OLD.status AND NOT (
   (OLD.status='scheduled' AND NEW.status IN ('in_progress','cancelled','no_show')) OR
   (OLD.status='in_progress' AND NEW.status='completed')) THEN
   RAISE EXCEPTION 'Недопустимый переход статуса' USING ERRCODE='23514';
  END IF;
  is_booking := (NEW.schedule_id,NEW.starts_at,NEW.ends_at) IS DISTINCT FROM
    (OLD.schedule_id,OLD.starts_at,OLD.ends_at);
  IF is_booking AND (OLD.status<>'scheduled' OR now_at>=OLD.starts_at OR NEW.status<>'scheduled') THEN
   RAISE EXCEPTION 'Перенос уже недоступен' USING ERRCODE='23514';
  END IF;
  IF NEW.status='cancelled' AND now_at>=OLD.starts_at THEN
   RAISE EXCEPTION 'Время отмены истекло' USING ERRCODE='23514';
  END IF;
  IF NEW.status='no_show' AND now_at<OLD.ends_at THEN
   RAISE EXCEPTION 'Приём ещё не закончился' USING ERRCODE='23514';
  END IF;
 END IF;
 IF NEW.starts_at<s.starts_at OR NEW.ends_at>s.ends_at OR
   mod(extract(epoch FROM NEW.starts_at-s.starts_at),1200)<>0 THEN
  RAISE EXCEPTION 'Время не соответствует расписанию' USING ERRCODE='23514';
 END IF;
 IF is_booking THEN
  IF NEW.status<>'scheduled' OR NEW.starts_at<=now_at OR NOT s.is_open OR
   NOT EXISTS(SELECT 1 FROM doctors d JOIN users u ON u.id=d.user_id
     WHERE d.id=s.doctor_id AND u.is_active) THEN
   RAISE EXCEPTION 'Время недоступно для записи' USING ERRCODE='23514';
  END IF;
  IF has_debt(NEW.patient_id) THEN
   RAISE EXCEPTION 'У пациента есть неоплаченный счёт' USING ERRCODE='23514';
  END IF;
 END IF;
 IF NEW.status='in_progress' AND (TG_OP='INSERT' OR OLD.status<>'in_progress') THEN
  IF now_at<NEW.starts_at OR now_at>=NEW.ends_at OR has_debt(NEW.patient_id) THEN
   RAISE EXCEPTION 'Начать приём сейчас нельзя: время или задолженность' USING ERRCODE='23514';
  END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER guard_appointment BEFORE INSERT OR UPDATE ON appointments
 FOR EACH ROW EXECUTE FUNCTION guard_appointment();

CREATE FUNCTION guard_content() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE apid integer; ap appointments; sid integer;
BEGIN
 IF TG_TABLE_NAME='medical_records' THEN
  apid:=coalesce(NEW.appointment_id,OLD.appointment_id);
  IF TG_OP='UPDATE' AND NEW.appointment_id<>OLD.appointment_id THEN
   RAISE EXCEPTION 'Связь протокола неизменяема' USING ERRCODE='23514';
  END IF;
 ELSIF TG_TABLE_NAME='diagnoses' THEN
  SELECT appointment_id INTO apid FROM medical_records WHERE id=coalesce(NEW.medical_record_id,OLD.medical_record_id);
  IF TG_OP='UPDATE' AND NEW.medical_record_id<>OLD.medical_record_id THEN
   RAISE EXCEPTION 'Связь диагноза неизменяема' USING ERRCODE='23514';
  END IF;
 ELSE
  apid:=coalesce(NEW.appointment_id,OLD.appointment_id);
  IF TG_OP='UPDATE' AND (NEW.appointment_id,NEW.service_id,NEW.unit_price)
    IS DISTINCT FROM (OLD.appointment_id,OLD.service_id,OLD.unit_price) THEN
   RAISE EXCEPTION 'Цена и связь услуги неизменяемы' USING ERRCODE='23514';
  END IF;
  IF TG_OP='INSERT' THEN
   SELECT d.specialty_id INTO sid FROM appointments a JOIN doctor_schedules s ON s.id=a.schedule_id
    JOIN doctors d ON d.id=s.doctor_id WHERE a.id=apid;
   IF NOT EXISTS(SELECT 1 FROM services v JOIN specialty_services ss ON ss.service_id=v.id
    WHERE v.id=NEW.service_id AND v.is_active AND ss.specialty_id=sid) THEN
    RAISE EXCEPTION 'Услуга недоступна специальности врача' USING ERRCODE='23514';
   END IF;
   SELECT current_price INTO NEW.unit_price FROM services WHERE id=NEW.service_id;
  END IF;
 END IF;
 SELECT * INTO STRICT ap FROM appointments WHERE id=apid;
 IF ap.status<>'in_progress' THEN
  RAISE EXCEPTION 'Медицинские данные меняются только во время приёма' USING ERRCODE='23514';
 END IF;
 IF TG_TABLE_NAME='medical_records' AND TG_OP='UPDATE' THEN NEW.updated_at:=clock_timestamp(); END IF;
 RETURN coalesce(NEW,OLD);
END $$;
CREATE TRIGGER guard_record BEFORE INSERT OR UPDATE OR DELETE ON medical_records FOR EACH ROW EXECUTE FUNCTION guard_content();
CREATE TRIGGER guard_diagnosis BEFORE INSERT OR UPDATE OR DELETE ON diagnoses FOR EACH ROW EXECUTE FUNCTION guard_content();
CREATE TRIGGER guard_service BEFORE INSERT OR UPDATE OR DELETE ON appointment_services FOR EACH ROW EXECUTE FUNCTION guard_content();

CREATE FUNCTION check_completion() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE ap appointments; mr medical_records; expected numeric;
BEGIN
 SELECT * INTO ap FROM appointments WHERE id=NEW.id;
 IF ap.status='completed' THEN
  SELECT * INTO mr FROM medical_records WHERE appointment_id=ap.id;
  IF mr.id IS NULL OR nullif(btrim(mr.complaints),'') IS NULL OR nullif(btrim(mr.conclusion),'') IS NULL
   OR (SELECT count(*) FROM diagnoses WHERE medical_record_id=mr.id AND is_primary)<>1 THEN
   RAISE EXCEPTION 'Не заполнен протокол или основной диагноз' USING ERRCODE='23514';
  END IF;
  SELECT sum(quantity*unit_price) INTO expected FROM appointment_services WHERE appointment_id=ap.id;
  IF expected IS NULL OR NOT EXISTS(SELECT 1 FROM invoices WHERE appointment_id=ap.id AND total_amount=expected) THEN
   RAISE EXCEPTION 'Нет корректного счёта или услуг' USING ERRCODE='23514';
  END IF;
 END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER completed_consistency AFTER INSERT OR UPDATE ON appointments
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_completion();

CREATE FUNCTION guard_invoice() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE expected numeric;
BEGIN
 IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Счёт удалять нельзя' USING ERRCODE='23514'; END IF;
 IF TG_OP='UPDATE' THEN
  IF (NEW.appointment_id,NEW.invoice_number,NEW.total_amount,NEW.issued_at)
   IS DISTINCT FROM (OLD.appointment_id,OLD.invoice_number,OLD.total_amount,OLD.issued_at)
   OR OLD.status='paid' OR NEW.status<>'paid'
   OR NOT EXISTS(SELECT 1 FROM payments WHERE invoice_id=NEW.id AND amount=NEW.total_amount) THEN
   RAISE EXCEPTION 'Недопустимое изменение счёта' USING ERRCODE='23514';
  END IF;
 ELSE
  SELECT sum(quantity*unit_price) INTO expected FROM appointment_services WHERE appointment_id=NEW.appointment_id;
  IF NEW.status<>'unpaid' OR expected IS DISTINCT FROM NEW.total_amount OR
   NOT EXISTS(SELECT 1 FROM appointments WHERE id=NEW.appointment_id AND status='completed') THEN
   RAISE EXCEPTION 'Счёт не соответствует завершённому приёму' USING ERRCODE='23514';
  END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER guard_invoice BEFORE INSERT OR UPDATE OR DELETE ON invoices FOR EACH ROW EXECUTE FUNCTION guard_invoice();
CREATE FUNCTION guard_payment() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP<>'INSERT' THEN RAISE EXCEPTION 'Платёж неизменяем' USING ERRCODE='23514'; END IF;
 IF NOT EXISTS(SELECT 1 FROM invoices WHERE id=NEW.invoice_id AND status='unpaid' AND total_amount=NEW.amount)
 OR NEW.created_by IS DISTINCT FROM actor_id() THEN
  RAISE EXCEPTION 'Сумма неверна или счёт уже оплачен' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER guard_payment BEFORE INSERT OR UPDATE OR DELETE ON payments FOR EACH ROW EXECUTE FUNCTION guard_payment();
CREATE FUNCTION settle_invoice() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 UPDATE invoices SET status='paid' WHERE id=NEW.invoice_id;
 RETURN NEW;
END $$;
CREATE TRIGGER settle_invoice AFTER INSERT ON payments FOR EACH ROW EXECUTE FUNCTION settle_invoice();

CREATE FUNCTION guard_user() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.role='admin' AND OLD.is_active AND (NOT NEW.is_active OR NEW.role<>'admin')
  AND NOT EXISTS(SELECT 1 FROM users WHERE role='admin' AND is_active AND id<>OLD.id) THEN
  RAISE EXCEPTION 'Нельзя отключить последнего администратора' USING ERRCODE='23514';
 END IF;
 IF TG_OP='UPDATE' AND EXISTS(SELECT 1 FROM doctors WHERE user_id=OLD.id) THEN
  IF NEW.role<>'doctor' THEN RAISE EXCEPTION 'Роль связанного врача неизменяема' USING ERRCODE='23514'; END IF;
  IF NOT NEW.is_active AND OLD.is_active AND EXISTS (
   SELECT 1 FROM appointments a JOIN doctor_schedules s ON s.id=a.schedule_id
   JOIN doctors d ON d.id=s.doctor_id WHERE d.user_id=OLD.id
   AND a.status IN ('scheduled','in_progress')) THEN
   RAISE EXCEPTION 'Сначала обработайте открытые записи врача' USING ERRCODE='23514';
  END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER guard_user BEFORE UPDATE ON users FOR EACH ROW EXECUTE FUNCTION guard_user();
CREATE FUNCTION guard_doctor() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NOT EXISTS(SELECT 1 FROM users WHERE id=NEW.user_id AND role='doctor') THEN
  RAISE EXCEPTION 'Учётная запись должна иметь роль doctor' USING ERRCODE='23514';
 END IF;
 IF TG_OP='UPDATE' AND (NEW.user_id,NEW.specialty_id) IS DISTINCT FROM (OLD.user_id,OLD.specialty_id)
  AND EXISTS(SELECT 1 FROM doctor_schedules WHERE doctor_id=OLD.id) THEN
  RAISE EXCEPTION 'Данные врача с расписанием менять нельзя' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER guard_doctor BEFORE INSERT OR UPDATE ON doctors FOR EACH ROW EXECUTE FUNCTION guard_doctor();

-- The single write entry point: app role has EXECUTE, but no direct table DML.
CREATE FUNCTION execute(action text, p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=clinic,pg_temp AS $$
DECLARE a appointments; s doctor_schedules; mrid integer; iid integer; outrow jsonb;
 ident integer; table_name text; cols text[]; k text; fields text; vals text; assigns text;
 pay payments; doctor_user integer;
BEGIN
 PERFORM clinic_lock();
 PERFORM require_roles('admin','registrar','doctor');
 IF action LIKE 'entity.%' THEN
  table_name:=p->>'entity'; ident:=(p->>'id')::integer;
  CASE table_name
   WHEN 'patients' THEN cols:=ARRAY['full_name','date_of_birth','phone','passport','email']; PERFORM require_roles('admin','registrar');
   WHEN 'users' THEN cols:=ARRAY['login','password_hash','full_name','role','is_active']; PERFORM require_roles('admin');
   WHEN 'doctors' THEN cols:=ARRAY['user_id','specialty_id']; PERFORM require_roles('admin');
   WHEN 'specialties' THEN cols:=ARRAY['name','description']; PERFORM require_roles('admin');
   WHEN 'offices' THEN cols:=ARRAY['number','floor','description']; PERFORM require_roles('admin');
   WHEN 'services' THEN cols:=ARRAY['code','name','description','current_price','is_active']; PERFORM require_roles('admin');
   WHEN 'diseases' THEN cols:=ARRAY['code','name','description']; PERFORM require_roles('admin');
   ELSE RAISE EXCEPTION 'Неизвестный справочник' USING ERRCODE='22023';
  END CASE;
  IF action='entity.delete' THEN
   IF table_name='users' THEN RAISE EXCEPTION 'Учётную запись нужно отключить' USING ERRCODE='23514'; END IF;
   EXECUTE format('DELETE FROM %I WHERE id=$1 RETURNING to_jsonb(%I.*)',table_name,table_name) INTO outrow USING ident;
  ELSE
   FOR k IN SELECT jsonb_object_keys(p->'data') LOOP
    IF NOT k=ANY(cols) THEN RAISE EXCEPTION 'Недопустимое поле %',k USING ERRCODE='22023'; END IF;
   END LOOP;
   SELECT string_agg(format('%I',key),','),
    string_agg(format('(jsonb_populate_record(NULL::%I,$1)).%I',table_name,key),','),
    string_agg(format('%I=(jsonb_populate_record(NULL::%I,$1)).%I',key,table_name,key),',')
    INTO fields,vals,assigns FROM jsonb_object_keys(p->'data') key;
   IF fields IS NULL THEN RAISE EXCEPTION 'Нет полей' USING ERRCODE='22023'; END IF;
   IF action='entity.create' THEN
    EXECUTE format('INSERT INTO %I (%s) SELECT %s RETURNING to_jsonb(%I.*)',table_name,fields,vals,table_name)
     INTO outrow USING p->'data';
   ELSIF action='entity.update' THEN
    EXECUTE format('UPDATE %I SET %s WHERE id=$2 RETURNING to_jsonb(%I.*)',table_name,assigns,table_name)
     INTO outrow USING p->'data',ident;
   ELSE RAISE EXCEPTION 'Неизвестная операция' USING ERRCODE='22023'; END IF;
  END IF;
  IF outrow IS NULL THEN RAISE EXCEPTION 'Объект не найден' USING ERRCODE='P0002'; END IF;
  RETURN outrow-'password_hash';
 ELSIF action='service.link' THEN
  PERFORM require_roles('admin');
  INSERT INTO specialty_services VALUES ((p->>'specialty_id')::integer,(p->>'service_id')::integer) ON CONFLICT DO NOTHING;
  RETURN p;
 ELSIF action='service.unlink' THEN
  PERFORM require_roles('admin');
  DELETE FROM specialty_services WHERE specialty_id=(p->>'specialty_id')::integer AND service_id=(p->>'service_id')::integer;
  RETURN p;
 ELSIF action LIKE 'schedule.%' THEN
  PERFORM require_roles('admin');
  IF action='schedule.create' THEN
   INSERT INTO doctor_schedules(doctor_id,office_id,starts_at,ends_at)
    VALUES((p->>'doctor_id')::integer,(p->>'office_id')::integer,(p->>'starts_at')::timestamptz,(p->>'ends_at')::timestamptz)
    RETURNING to_jsonb(doctor_schedules.*) INTO outrow;
  ELSIF action='schedule.update' THEN
   UPDATE doctor_schedules SET
    doctor_id=coalesce((p->>'doctor_id')::integer,doctor_id), office_id=coalesce((p->>'office_id')::integer,office_id),
    starts_at=coalesce((p->>'starts_at')::timestamptz,starts_at), ends_at=coalesce((p->>'ends_at')::timestamptz,ends_at),
    is_open=coalesce((p->>'is_open')::boolean,is_open) WHERE id=(p->>'id')::integer
    RETURNING to_jsonb(doctor_schedules.*) INTO outrow;
  ELSIF action='schedule.delete' THEN
   DELETE FROM doctor_schedules WHERE id=(p->>'id')::integer RETURNING to_jsonb(doctor_schedules.*) INTO outrow;
  END IF;
  IF outrow IS NULL THEN RAISE EXCEPTION 'Интервал не найден' USING ERRCODE='P0002'; END IF;
  RETURN outrow;
 ELSIF action='appointment.book' THEN
  PERFORM require_roles('admin','registrar');
  INSERT INTO appointments(schedule_id,patient_id,starts_at,ends_at,reason_for_visit)
   VALUES((p->>'schedule_id')::integer,(p->>'patient_id')::integer,(p->>'starts_at')::timestamptz,
   (p->>'starts_at')::timestamptz+interval '20 minutes',p->>'reason_for_visit') RETURNING to_jsonb(appointments.*) INTO outrow;
  RETURN outrow;
 ELSIF action='invoice.pay' THEN
  PERFORM require_roles('admin','registrar');
  SELECT * INTO pay FROM payments WHERE idempotency_key=(p->>'idempotency_key')::uuid;
  IF FOUND THEN
   IF pay.invoice_id<>(p->>'invoice_id')::integer OR pay.amount<>(p->>'amount')::numeric OR pay.method<>p->>'method' THEN
    RAISE EXCEPTION 'Ключ повторён с другим содержимым' USING ERRCODE='23505';
   END IF;
   RETURN to_jsonb(pay);
  END IF;
  INSERT INTO payments(invoice_id,amount,method,idempotency_key,created_by)
   VALUES((p->>'invoice_id')::integer,(p->>'amount')::numeric,p->>'method',(p->>'idempotency_key')::uuid,actor_id())
   RETURNING to_jsonb(payments.*) INTO outrow;
  RETURN outrow;
 END IF;
 SELECT * INTO a FROM appointments WHERE id=(p->>'appointment_id')::integer;
 IF NOT FOUND THEN RAISE EXCEPTION 'Приём не найден' USING ERRCODE='P0002'; END IF;
 SELECT * INTO STRICT s FROM doctor_schedules WHERE id=a.schedule_id;
 IF action IN ('appointment.cancel','appointment.move','appointment.no_show') THEN
  IF action='appointment.no_show' THEN
   PERFORM require_roles('registrar','doctor');
   IF EXISTS(SELECT 1 FROM users WHERE id=actor_id() AND role='doctor') AND
    NOT EXISTS(SELECT 1 FROM doctors WHERE id=s.doctor_id AND user_id=actor_id()) THEN
    RAISE EXCEPTION 'Чужой приём' USING ERRCODE='42501';
   END IF;
   UPDATE appointments SET status='no_show' WHERE id=a.id;
  ELSE
   PERFORM require_roles('admin','registrar');
   IF nullif(btrim(p->>'reason'),'') IS NULL THEN RAISE EXCEPTION 'Укажите причину' USING ERRCODE='23514'; END IF;
   PERFORM set_config('clinic.reason',p->>'reason',true);
   IF action='appointment.cancel' THEN
    UPDATE appointments SET status='cancelled',cancellation_reason=p->>'reason' WHERE id=a.id;
   ELSE
    UPDATE appointments SET schedule_id=(p->>'schedule_id')::integer,starts_at=(p->>'starts_at')::timestamptz,
     ends_at=(p->>'starts_at')::timestamptz+interval '20 minutes' WHERE id=a.id;
   END IF;
  END IF;
 ELSE
  PERFORM require_roles('doctor');
  SELECT user_id INTO doctor_user FROM doctors WHERE id=s.doctor_id;
  IF doctor_user<>actor_id() THEN RAISE EXCEPTION 'Чужой приём' USING ERRCODE='42501'; END IF;
  SELECT id INTO mrid FROM medical_records WHERE appointment_id=a.id;
  CASE action
   WHEN 'appointment.start' THEN
    IF a.status<>'scheduled' THEN RAISE EXCEPTION 'Приём уже начат или закрыт' USING ERRCODE='23514'; END IF;
    UPDATE appointments SET status='in_progress',actual_started_at=clock_timestamp() WHERE id=a.id;
    INSERT INTO medical_records(appointment_id) VALUES(a.id);
   WHEN 'record.save' THEN
    UPDATE medical_records SET complaints=p->>'complaints',examination=p->>'examination',
     conclusion=p->>'conclusion',recommendations=p->>'recommendations' WHERE id=mrid;
    IF NOT FOUND THEN RAISE EXCEPTION 'Сначала начните приём' USING ERRCODE='23514'; END IF;
   WHEN 'diagnosis.add' THEN
    INSERT INTO diagnoses(medical_record_id,disease_id,is_primary,description)
     VALUES(mrid,(p->>'disease_id')::integer,coalesce((p->>'is_primary')::boolean,false),p->>'description');
   WHEN 'diagnosis.remove' THEN
    DELETE FROM diagnoses WHERE id=(p->>'diagnosis_id')::integer AND medical_record_id=mrid;
    IF NOT FOUND THEN RAISE EXCEPTION 'Диагноз не найден' USING ERRCODE='P0002'; END IF;
   WHEN 'service.add' THEN
    IF EXISTS(SELECT 1 FROM appointment_services WHERE appointment_id=a.id AND service_id=(p->>'service_id')::integer) THEN
     UPDATE appointment_services SET quantity=(p->>'quantity')::integer WHERE appointment_id=a.id AND service_id=(p->>'service_id')::integer;
    ELSE
     INSERT INTO appointment_services(appointment_id,service_id,quantity,unit_price)
      VALUES(a.id,(p->>'service_id')::integer,(p->>'quantity')::integer,1);
    END IF;
   WHEN 'service.remove' THEN
    DELETE FROM appointment_services WHERE appointment_id=a.id AND service_id=(p->>'service_id')::integer;
    IF NOT FOUND THEN RAISE EXCEPTION 'Услуга не найдена' USING ERRCODE='P0002'; END IF;
   WHEN 'appointment.complete' THEN
    IF a.status<>'in_progress' THEN RAISE EXCEPTION 'Приём не начат' USING ERRCODE='23514'; END IF;
    UPDATE appointments SET status='completed',actual_completed_at=clock_timestamp() WHERE id=a.id;
    INSERT INTO invoices(appointment_id,invoice_number,total_amount)
     SELECT a.id,'INV-'||a.id,sum(quantity*unit_price) FROM appointment_services WHERE appointment_id=a.id
     RETURNING id INTO iid;
   ELSE RAISE EXCEPTION 'Неизвестная операция' USING ERRCODE='22023';
  END CASE;
 END IF;
 SELECT to_jsonb(appointments.*) INTO outrow FROM appointments WHERE id=a.id;
 RETURN outrow;
END $$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA clinic FROM PUBLIC;
