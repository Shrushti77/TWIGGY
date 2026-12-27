-- Reference PostgreSQL migration for production Supabase deployments.
-- Safe and idempotent: preserves all existing rows in restaurants, dishes, users, orders.

ALTER TABLE confirmations
  ADD COLUMN IF NOT EXISTS requires_high_value_approval BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS high_value_approved BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS high_value_approved_at TIMESTAMPTZ NULL;

ALTER TABLE orders
  ADD COLUMN IF NOT EXISTS eta_minutes INTEGER NULL,
  ADD COLUMN IF NOT EXISTS high_value_approved BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS confirmation_id VARCHAR(64) NULL;

ALTER TABLE conversations
  ADD COLUMN IF NOT EXISTS title VARCHAR(160) NULL,
  ADD COLUMN IF NOT EXISTS last_tool_trace JSON NULL;

CREATE INDEX IF NOT EXISTS ix_dishes_restaurant_veg ON dishes (restaurant_id, veg_type);
CREATE INDEX IF NOT EXISTS ix_orders_user_created ON orders (user_id, created_at);
CREATE INDEX IF NOT EXISTS ix_confirmations_user_used ON confirmations (user_id, used);
