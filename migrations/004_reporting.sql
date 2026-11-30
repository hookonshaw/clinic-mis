SET search_path=clinic,public;
CREATE VIEW v_appointments AS
 SELECT a.*,s.doctor_id,s.office_id,u.full_name AS doctor_name,p.full_name AS patient_name,
 o.number AS office_number FROM appointments a
 JOIN doctor_schedules s ON s.id=a.schedule_id JOIN doctors d ON d.id=s.doctor_id
 JOIN users u ON u.id=d.user_id JOIN patients p ON p.id=a.patient_id JOIN offices o ON o.id=s.office_id;
CREATE VIEW v_invoice_balances AS
 SELECT i.*,a.patient_id,p.full_name AS patient_name,
 coalesce(pay.amount,0::numeric) AS paid_amount,i.total_amount-coalesce(pay.amount,0::numeric) AS balance
 FROM invoices i JOIN appointments a ON a.id=i.appointment_id JOIN patients p ON p.id=a.patient_id
 LEFT JOIN payments pay ON pay.invoice_id=i.id;
CREATE MATERIALIZED VIEW mv_monthly_services AS
 SELECT date_trunc('month',a.actual_completed_at AT TIME ZONE 'Europe/Moscow')::date AS month,
 x.service_id,count(DISTINCT a.id) AS visits,sum(x.quantity) AS quantity,
 sum(x.quantity*x.unit_price) AS billed_amount
 FROM appointments a JOIN appointment_services x ON x.appointment_id=a.id
 WHERE a.status='completed' GROUP BY 1,2;
CREATE UNIQUE INDEX monthly_services_key ON mv_monthly_services(month,service_id);
CREATE TABLE report_refresh (
 name text PRIMARY KEY, refreshed_at timestamptz NOT NULL
);
INSERT INTO report_refresh VALUES ('monthly_services',clock_timestamp());
CREATE FUNCTION refresh_reports() RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=clinic,pg_temp AS $$
BEGIN
 PERFORM require_roles('admin');
 PERFORM pg_advisory_xact_lock(72401,2);
 REFRESH MATERIALIZED VIEW mv_monthly_services;
 UPDATE report_refresh SET refreshed_at=clock_timestamp() WHERE name='monthly_services';
END $$;
REVOKE ALL ON FUNCTION refresh_reports() FROM PUBLIC;
