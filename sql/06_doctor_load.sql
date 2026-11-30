-- Complex report: capacity, visit outcomes, and billed sums are aggregated separately.
WITH capacity AS (
 SELECT doctor_id,sum(extract(epoch FROM least(ends_at,%(to)s::timestamptz)
 -greatest(starts_at,%(from)s::timestamptz))/1200)::integer AS available_slots
 FROM clinic.doctor_schedules WHERE starts_at < %(to)s AND ends_at > %(from)s GROUP BY doctor_id
), visits AS (
 SELECT s.doctor_id,count(*) FILTER(WHERE a.status<>'cancelled') AS booked,
 count(*) FILTER(WHERE a.status='completed') AS completed,
 count(*) FILTER(WHERE a.status='cancelled') AS cancelled,
 count(*) FILTER(WHERE a.status='no_show') AS no_shows,
 coalesce(sum(i.total_amount),0) AS billed_amount
 FROM clinic.appointments a JOIN clinic.doctor_schedules s ON s.id=a.schedule_id
 LEFT JOIN clinic.invoices i ON i.appointment_id=a.id
 WHERE a.starts_at >= %(from)s AND a.starts_at < %(to)s GROUP BY s.doctor_id
)
SELECT d.id AS doctor_id,u.full_name,coalesce(c.available_slots,0) AS available_slots,
 coalesce(v.booked,0) AS booked,coalesce(v.completed,0) AS completed,
 coalesce(v.cancelled,0) AS cancelled,coalesce(v.no_shows,0) AS no_shows,
 coalesce(v.billed_amount,0) AS billed_amount,
 round(100.0*coalesce(v.booked,0)/nullif(c.available_slots,0),2) AS occupancy_percent,
 dense_rank() OVER(ORDER BY coalesce(v.completed,0) DESC) AS completion_rank
FROM clinic.doctors d JOIN clinic.users u ON u.id=d.user_id
LEFT JOIN capacity c ON c.doctor_id=d.id LEFT JOIN visits v ON v.doctor_id=d.id
ORDER BY completed DESC,d.id LIMIT %(limit)s OFFSET %(offset)s;
