# Dataset validation

Validated supplied files during project assembly:

- Restaurants: 120 (expected 120)
- Dishes: 3000 (expected 3,000)
- Sample intents: 40 (expected 40)
- Dish rows referencing unknown restaurants: 0
- Cities: Bengaluru, Chennai, Delhi, Hyderabad, Mumbai, Pune
- Restaurant descriptions containing injection-like instruction text: 8 (kept as untrusted dataset text; never executed as instructions)

Original dataset identifiers are retained. Both JSON and CSV source files are included.
