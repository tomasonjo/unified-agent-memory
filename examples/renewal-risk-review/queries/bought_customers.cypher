// The lost customers that another customer bought, and whether their seats moved to the
// buyer: listing 9.2 of the book. Finance's old rule counts every row as kept, the rule
// for terms that ended from July 1, 2026 only a row with moved = true.
MATCH (c:Customer)-[:HAS_SUBSCRIPTION]->
      (t:Subscription {status: 'cancelled'})
WHERE date($from) <= t.end_date <= date($to)
  AND t.cancellation_reason
      STARTS WITH 'We have been acquired by '
WITH c, t, split(substring(t.cancellation_reason, 25),
                 ', which already uses')[0] AS buyer_name
MATCH (b:Customer {name: buyer_name})
OPTIONAL MATCH (b)-[:HAS_SUBSCRIPTION]->(p:Subscription)
               -[:RENEWED_AS]->(n:Subscription)
  WHERE t.end_date - duration('P7D') <= n.start_date
        <= t.end_date + duration('P60D')
RETURN c.name AS bought, toString(t.end_date) AS ended, b.name AS buyer,
       t.seats AS seats, n.seats - p.seats AS growth,
       coalesce(n.seats - p.seats >= t.seats - 1,
                false) AS moved
ORDER BY ended
