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

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA clinic FROM PUBLIC;
