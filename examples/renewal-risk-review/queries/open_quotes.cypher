UNWIND $customer_ids AS customer_id
MATCH (:Customer {customer_id: customer_id})-[:HAS_OPPORTUNITY]->
      (o:Opportunity {type: 'Renewal'})
WHERE NOT o.stage STARTS WITH 'Closed'
OPTIONAL MATCH (o)-[:HAS_QUOTE]->(q:Quote)
WITH customer_id, o, q ORDER BY q.version DESC
WITH customer_id, o, collect(q)[0] AS q
OPTIONAL MATCH (q)-[:APPROVED_BY]->(e:Employee)
RETURN customer_id, o.opportunity_id AS opportunity_id, o.stage AS stage,
       o.next_step AS next_step, q.quote_id AS quote_id,
       q.discount_pct AS discount_pct, q.term_months AS term_months,
       q.approval_required AS approval_required, e.email AS approved_by
ORDER BY customer_id, opportunity_id
