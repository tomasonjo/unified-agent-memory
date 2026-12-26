MATCH (c:Customer)-[:HAS_SUBSCRIPTION]->(s:Subscription)
WHERE date($start) <= s.end_date <= date($end)
  AND c.domain <> 'company.com'
OPTIONAL MATCH (c)-[:OWNED_BY]->(ae:Employee)
RETURN c.customer_id AS customer_id, c.name AS name,
       s.plan AS plan, toString(s.end_date) AS end_date,
       s.seats AS seats, s.arr_usd AS arr_usd,
       ae.email AS owner
ORDER BY end_date, customer_id
