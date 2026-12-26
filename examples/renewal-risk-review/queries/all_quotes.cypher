MATCH (q:Quote)
RETURN q.quote_id AS quote_id, q.discount_pct AS discount_pct,
       q.term_months AS term_months, q.approval_required AS approval_required
