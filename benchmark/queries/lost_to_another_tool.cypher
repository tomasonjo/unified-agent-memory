// The customers whose new parent company uses another tool. Their note looks like the
// one of a bought customer, but finance counts them as lost.
MATCH (c:Customer)-[:HAS_SUBSCRIPTION]->(t:Subscription)
WHERE date($from) <= t.end_date <= date($to) AND t.status <> 'renewed'
  AND t.cancellation_reason CONTAINS 'the parent company already uses another'
RETURN DISTINCT c.name AS name ORDER BY name
