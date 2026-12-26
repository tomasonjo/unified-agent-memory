// Yearly customers with one current term, as billing has them. The CRM export of
// crm-check is made from these rows, with a few planted differences.
MATCH (c:Customer)-[:HAS_SUBSCRIPTION]->(s:Subscription {status: 'active', plan: 'yearly'})
MATCH (c)-[:OWNED_BY]->(e:Employee)
WHERE s.end_date > date('2026-11-30') AND NOT c.name CONTAINS 'INTERNAL'
WITH c, e, collect(s) AS terms
WHERE size(terms) = 1
RETURN c.customer_id AS id, c.name AS name, terms[0].seats AS seats,
       toString(terms[0].end_date) AS ends, e.name AS owner
ORDER BY id LIMIT 200
