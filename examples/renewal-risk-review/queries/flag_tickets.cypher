UNWIND $customer_ids AS customer_id
MATCH (:Customer {customer_id: customer_id})-[:HAS_TICKET]->(t:SupportTicket)
WHERE t.created_date >= date($as_of) - duration('P90D')
   OR t.category = 'Account'
RETURN customer_id, t.ticket_id AS ticket_id,
       toString(t.created_date) AS created, t.category AS category,
       t.created_date >= date($as_of) - duration('P90D') AS recent
ORDER BY customer_id, created, ticket_id
