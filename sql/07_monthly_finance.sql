-- Complex report: independent invoice/payment timelines, including empty months.
WITH months AS (
 SELECT generate_series(date_trunc('month',%(from)s::timestamptz AT TIME ZONE 'Europe/Moscow'),
 date_trunc('month',(%(to)s::timestamptz-interval '1 microsecond') AT TIME ZONE 'Europe/Moscow'),interval '1 month')::date AS month
), billed AS (
 SELECT date_trunc('month',issued_at AT TIME ZONE 'Europe/Moscow')::date AS month,sum(total_amount) AS amount
 FROM clinic.invoices WHERE issued_at >= %(from)s AND issued_at < %(to)s GROUP BY 1
), received AS (
 SELECT date_trunc('month',paid_at AT TIME ZONE 'Europe/Moscow')::date AS month,sum(amount) AS amount
 FROM clinic.payments WHERE paid_at >= %(from)s AND paid_at < %(to)s GROUP BY 1
), combined AS (
 SELECT m.month,coalesce(b.amount,0) AS billed,coalesce(r.amount,0) AS received
 FROM months m LEFT JOIN billed b USING(month) LEFT JOIN received r USING(month)
)
SELECT *,received-lag(received) OVER(ORDER BY month) AS received_change,
 sum(received) OVER(ORDER BY month) AS cumulative_received
FROM combined ORDER BY month LIMIT %(limit)s OFFSET %(offset)s;
