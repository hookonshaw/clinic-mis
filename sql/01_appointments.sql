SELECT id,patient_name,doctor_name,office_number,starts_at,ends_at,status
FROM clinic.v_appointments WHERE starts_at >= %(from)s AND starts_at < %(to)s
ORDER BY starts_at,id LIMIT %(limit)s OFFSET %(offset)s;
