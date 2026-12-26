// Due and renewed in a period, before any rule of finance: the query for table 1 in
// examples/sales-data/README.md. $plan is 'yearly', 'monthly', or null for both.
MATCH (c:Customer)-[:HAS_SUBSCRIPTION]->(s:Subscription)
WHERE date($from) <= s.end_date <= date($to)
  AND ($plan IS NULL OR s.plan = $plan)
WITH c, collect(s.status) AS statuses
RETURN count(c) AS due,
       count(CASE WHEN all(x IN statuses WHERE x = 'renewed') THEN 1 END) AS renewed
