CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE SCHEMA clinic;
SET search_path = clinic, public;

CREATE TABLE users (
 id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 login varchar(100) NOT NULL CHECK (btrim(login) <> ''),
 password_hash text NOT NULL,
 full_name varchar(255) NOT NULL CHECK (btrim(full_name) <> ''),
 role text NOT NULL CHECK (role IN ('admin','registrar','doctor')),
 is_active boolean NOT NULL DEFAULT true,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE UNIQUE INDEX users_login_ci ON users (lower(login));
CREATE TABLE auth_sessions (
 token_hash text PRIMARY KEY, user_id integer NOT NULL REFERENCES users ON DELETE CASCADE,
 expires_at timestamptz NOT NULL
);
CREATE TABLE specialties (
 id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 name varchar(150) NOT NULL UNIQUE CHECK (btrim(name) <> ''), description text
);
CREATE TABLE doctors (
 id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 user_id integer NOT NULL UNIQUE REFERENCES users ON DELETE RESTRICT,
 specialty_id integer NOT NULL REFERENCES specialties ON DELETE RESTRICT
);
CREATE TABLE offices (
 id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 number varchar(20) NOT NULL UNIQUE CHECK (btrim(number) <> ''),
 floor smallint NOT NULL, description text
);
CREATE TABLE patients (
 id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 full_name varchar(255) NOT NULL CHECK (btrim(full_name) <> ''),
 date_of_birth date NOT NULL CHECK (date_of_birth <= CURRENT_DATE),
 phone varchar(30) NOT NULL CHECK (btrim(phone) <> ''),
 passport varchar(30) UNIQUE CHECK (passport IS NULL OR btrim(passport) <> ''),
 email varchar(255), created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE services (
 id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 code varchar(30) NOT NULL UNIQUE CHECK (btrim(code) <> ''),
 name varchar(255) NOT NULL CHECK (btrim(name) <> ''), description text,
 current_price numeric(12,2) NOT NULL CHECK (current_price > 0),
 is_active boolean NOT NULL DEFAULT true
);
CREATE TABLE specialty_services (
 specialty_id integer NOT NULL REFERENCES specialties ON DELETE RESTRICT,
 service_id integer NOT NULL REFERENCES services ON DELETE RESTRICT,
 PRIMARY KEY (specialty_id, service_id)
);
CREATE TABLE doctor_schedules (
 id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 doctor_id integer NOT NULL REFERENCES doctors ON DELETE RESTRICT,
 office_id integer NOT NULL REFERENCES offices ON DELETE RESTRICT,
 starts_at timestamptz NOT NULL, ends_at timestamptz NOT NULL,
 is_open boolean NOT NULL DEFAULT true,
 CHECK (ends_at > starts_at AND mod(extract(epoch FROM ends_at-starts_at),1200)=0),
 EXCLUDE USING gist (doctor_id WITH =, tstzrange(starts_at,ends_at,'[)') WITH &&),
 EXCLUDE USING gist (office_id WITH =, tstzrange(starts_at,ends_at,'[)') WITH &&)
);
CREATE TABLE appointments (
 id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 schedule_id integer NOT NULL REFERENCES doctor_schedules ON DELETE RESTRICT,
 patient_id integer NOT NULL REFERENCES patients ON DELETE RESTRICT,
 starts_at timestamptz NOT NULL, ends_at timestamptz NOT NULL,
 status text NOT NULL DEFAULT 'scheduled'
  CHECK (status IN ('scheduled','in_progress','completed','cancelled','no_show')),
 cancellation_reason text,
 actual_started_at timestamptz, actual_completed_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 CHECK (ends_at-starts_at=interval '20 minutes'),
 CHECK (status <> 'cancelled' OR nullif(btrim(cancellation_reason),'') IS NOT NULL),
 CHECK ((status IN ('in_progress','completed')) = (actual_started_at IS NOT NULL)),
 CHECK ((status='completed') = (actual_completed_at IS NOT NULL)),
 CHECK (actual_started_at IS NULL OR (actual_started_at >= starts_at AND actual_started_at < ends_at)),
 CHECK (actual_completed_at IS NULL OR actual_completed_at >= actual_started_at),
 EXCLUDE USING gist (patient_id WITH =, tstzrange(starts_at,ends_at,'[)') WITH &&)
  WHERE (status <> 'cancelled'),
 EXCLUDE USING gist (schedule_id WITH =, tstzrange(starts_at,ends_at,'[)') WITH &&)
  WHERE (status <> 'cancelled')
);
CREATE TABLE medical_records (
 id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 appointment_id integer NOT NULL UNIQUE REFERENCES appointments ON DELETE RESTRICT,
 complaints text, examination text, conclusion text, recommendations text,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE diseases (
 id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 code varchar(20) NOT NULL UNIQUE CHECK (btrim(code) <> ''),
 name varchar(255) NOT NULL CHECK (btrim(name) <> ''), description text
);
CREATE TABLE diagnoses (
 id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 medical_record_id integer NOT NULL REFERENCES medical_records ON DELETE RESTRICT,
 disease_id integer NOT NULL REFERENCES diseases ON DELETE RESTRICT,
 is_primary boolean NOT NULL DEFAULT false, description text,
 UNIQUE (medical_record_id,disease_id)
);
CREATE UNIQUE INDEX one_primary_diagnosis ON diagnoses (medical_record_id) WHERE is_primary;
CREATE TABLE appointment_services (
 id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 appointment_id integer NOT NULL REFERENCES appointments ON DELETE RESTRICT,
 service_id integer NOT NULL REFERENCES services ON DELETE RESTRICT,
 quantity integer NOT NULL CHECK (quantity > 0),
 unit_price numeric(12,2) NOT NULL CHECK (unit_price > 0),
 UNIQUE (appointment_id,service_id)
);
CREATE TABLE invoices (
 id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 appointment_id integer NOT NULL UNIQUE REFERENCES appointments ON DELETE RESTRICT,
 invoice_number text NOT NULL UNIQUE,
 total_amount numeric(12,2) NOT NULL CHECK (total_amount > 0),
 status text NOT NULL DEFAULT 'unpaid' CHECK (status IN ('unpaid','paid')),
 issued_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE payments (
 id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 invoice_id integer NOT NULL UNIQUE REFERENCES invoices ON DELETE RESTRICT,
 amount numeric(12,2) NOT NULL CHECK (amount > 0),
 method text NOT NULL CHECK (method IN ('cash','card')),
 idempotency_key uuid NOT NULL UNIQUE,
 created_by integer NOT NULL REFERENCES users ON DELETE RESTRICT,
 paid_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE audit_log (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 entity_type text NOT NULL, entity_id integer NOT NULL,
 operation text NOT NULL, old_data jsonb, new_data jsonb,
 actor_user_id integer REFERENCES users ON DELETE RESTRICT,
 reason text, changed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX appointments_schedule ON appointments(schedule_id);
CREATE INDEX appointments_patient ON appointments(patient_id);
CREATE INDEX diagnoses_disease ON diagnoses(disease_id);
CREATE INDEX schedules_doctor ON doctor_schedules(doctor_id);
CREATE INDEX invoices_unpaid ON invoices(appointment_id) WHERE status='unpaid';
CREATE INDEX audit_entity ON audit_log(entity_type,entity_id,changed_at);
