-- Index definitions used by scripts/benchmark.py.
-- Apply only to the separate performance database.
CREATE INDEX bench_appointments_time ON clinic.appointments(starts_at,id);
CREATE INDEX bench_completed_time ON clinic.appointments(actual_completed_at,id) WHERE status='completed';
CREATE INDEX bench_unpaid_time ON clinic.invoices(issued_at,appointment_id) INCLUDE(total_amount) WHERE status='unpaid';
ANALYZE clinic.appointments;
ANALYZE clinic.invoices;
