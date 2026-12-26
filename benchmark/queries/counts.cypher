// How much the sales database holds. A first look at whether the data is complete.
RETURN COUNT { (:Customer) } AS customers, COUNT { (:Subscription) } AS subscriptions,
       COUNT { (:Employee) } AS employees
