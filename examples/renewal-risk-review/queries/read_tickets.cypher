MATCH (:Customer {customer_id: $customer_id})-[:HAS_TICKET]->(t:SupportTicket)
WHERE t.ticket_id IN $ticket_ids
RETURN t.ticket_id AS ticket_id, toString(t.created_date) AS created,
       t.category AS category, t.subject AS subject, t.body AS body
ORDER BY created, ticket_id
