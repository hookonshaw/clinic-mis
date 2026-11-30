-- LAG is calculated over full history, then filtered: the previous visit may precede the period.
WITH history AS (
 SELECT a.id,a.patient_id,s.doctor_id,a.starts_at,
 lag(a.starts_at) OVER(PARTITION BY a.patient_id,s.doctor_id ORDER BY a.starts_at,a.id) AS previous_visit
 FROM clinic.appointments a JOIN clinic.doctor_schedules s ON s.id=a.schedule_id WHERE a.status='completed'
), intervals AS (
 SELECT *,extract(epoch FROM starts_at-previous_visit)/86400 AS days_between
 FROM history WHERE starts_at >= %(from)s AND starts_at < %(to)s AND previous_visit IS NOT NULL
)
SELECT i.doctor_id,u.full_name,count(*) AS repeat_visits,round(avg(days_between),2) AS average_days_between
FROM intervals i JOIN clinic.doctors d ON d.id=i.doctor_id JOIN clinic.users u ON u.id=d.user_id
GROUP BY i.doctor_id,u.full_name ORDER BY repeat_visits DESC,i.doctor_id
LIMIT %(limit)s OFFSET %(offset)s;
