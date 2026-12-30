-- Apply only to the isolated test database before enabling Toss test payments.
ALTER TABLE public.orders
    ADD COLUMN IF NOT EXISTS toss_payment_key text;

CREATE UNIQUE INDEX IF NOT EXISTS orders_toss_payment_key_unique
    ON public.orders (toss_payment_key)
    WHERE toss_payment_key IS NOT NULL;
