// The customer records without any subscription. The CRM sync created them as second
// records of existing customers; Sam accepts them in crm-check.
MATCH (c:Customer)
WHERE NOT (c)-[:HAS_SUBSCRIPTION]->()
OPTIONAL MATCH (c)-[:OWNED_BY]->(e:Employee)
RETURN c.customer_id AS id, c.name AS name, e.name AS owner
ORDER BY id
