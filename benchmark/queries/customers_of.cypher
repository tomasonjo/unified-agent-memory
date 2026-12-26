// The customers of one account executive ($owner) with their current term: when it
// ends, what it is worth in a year, and who pays the bills when it is another company.
// Used by: renewal-brief, three-teams, large-memory, held-out-offers, placement.
MATCH (:Employee {name: $owner})<-[:OWNED_BY]-(c:Customer)
      -[:HAS_SUBSCRIPTION]->(s:Subscription {status: 'active'})
OPTIONAL MATCH (c)-[:HAS_SUBSCRIPTION]->()<-[:PAYS]-()-[:PAID_BY]->(payer)
  WHERE payer <> c
RETURN DISTINCT c.name AS name, c.customer_id AS id, toString(s.end_date) AS ends,
       s.arr_usd AS arr, s.seats AS seats, payer.name AS payer
ORDER BY ends, name
