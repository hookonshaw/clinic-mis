SELECT patient_id,patient_name,count(*) AS unpaid_invoices,sum(balance) AS debt,
 min(issued_at) AS oldest_invoice
FROM clinic.v_invoice_balances
WHERE status='unpaid' AND issued_at >= %(from)s AND issued_at < %(to)s
GROUP BY patient_id,patient_name HAVING sum(balance)>0
ORDER BY debt DESC,patient_id LIMIT %(limit)s OFFSET %(offset)s;
