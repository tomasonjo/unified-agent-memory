// The six customers that left last and have no current term. A CRM export that still
// shows two of them with a term is a true finding of crm-check.
MATCH (c:Customer {status: 'churned'})-[:HAS_SUBSCRIPTION]->(s:Subscription)
WITH c, max(s.end_date) AS last, collect(s) AS terms
WHERE none(x IN terms WHERE x.status = 'active')
MATCH (c)-[:OWNED_BY]->(e:Employee)
RETURN c.customer_id AS id, c.name AS name, toString(last) AS ends,
       terms[0].seats AS seats, e.name AS owner
ORDER BY last DESC LIMIT 6
