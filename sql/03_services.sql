WITH totals AS (
 SELECT x.service_id,sum(x.quantity) AS quantity,sum(x.quantity*x.unit_price) AS billed_amount
 FROM clinic.appointment_services x JOIN clinic.appointments a ON a.id=x.appointment_id
 WHERE a.status='completed' AND a.actual_completed_at >= %(from)s AND a.actual_completed_at < %(to)s
 GROUP BY x.service_id
)
SELECT s.id,s.name,t.quantity,t.billed_amount,
 dense_rank() OVER(ORDER BY t.billed_amount DESC) AS revenue_rank
FROM totals t JOIN clinic.services s ON s.id=t.service_id
ORDER BY billed_amount DESC,s.id LIMIT %(limit)s OFFSET %(offset)s;
