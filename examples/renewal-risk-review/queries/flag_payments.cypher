UNWIND $customer_ids AS customer_id
MATCH (:Customer {customer_id: customer_id})
      -[:HAS_SUBSCRIPTION]->(:Subscription)<-[:PAYS]-(p:Payment)
WITH customer_id, count(p) AS payments,
     [x IN collect(p) WHERE x.status = 'failed'
      AND x.payment_date >= date($as_of) - duration('P90D')] AS failed
RETURN customer_id, payments, size(failed) AS failed,
       [x IN failed | x.failure_reason] AS reasons,
       toString(reduce(day = null, x IN failed |
         CASE WHEN day IS NULL OR x.payment_date > day THEN x.payment_date ELSE day END)) AS newest
