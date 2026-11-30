-- Patients who have bookings in the interval, but no completed visit in it.
SELECT p.id,p.full_name FROM clinic.patients p
WHERE EXISTS(SELECT 1 FROM clinic.appointments a WHERE a.patient_id=p.id
 AND a.starts_at >= %(from)s AND a.starts_at < %(to)s)
AND NOT EXISTS(SELECT 1 FROM clinic.appointments a WHERE a.patient_id=p.id
 AND a.status='completed' AND a.starts_at >= %(from)s AND a.starts_at < %(to)s)
ORDER BY p.id LIMIT %(limit)s OFFSET %(offset)s;
