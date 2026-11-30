SELECT s.doctor_id,u.full_name,count(*) AS total,
 count(*) FILTER(WHERE a.status='cancelled') AS cancelled,
 count(*) FILTER(WHERE a.status='no_show') AS no_shows,
 round(100.0*count(*) FILTER(WHERE a.status IN ('cancelled','no_show'))/count(*),2) AS lost_percent
FROM clinic.appointments a JOIN clinic.doctor_schedules s ON s.id=a.schedule_id
JOIN clinic.doctors d ON d.id=s.doctor_id JOIN clinic.users u ON u.id=d.user_id
WHERE a.starts_at >= %(from)s AND a.starts_at < %(to)s
GROUP BY s.doctor_id,u.full_name HAVING count(*) FILTER(WHERE a.status IN ('cancelled','no_show'))>0
ORDER BY lost_percent DESC,s.doctor_id LIMIT %(limit)s OFFSET %(offset)s;
