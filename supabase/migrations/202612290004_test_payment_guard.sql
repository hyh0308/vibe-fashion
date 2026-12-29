-- Apply only to an isolated test database.
ALTER TABLE public.orders ADD COLUMN IF NOT EXISTS paid_at timestamptz;
ALTER TABLE public.orders ADD COLUMN payment_attempt_id uuid;

CREATE UNIQUE INDEX test_one_pending_order_per_user
    ON public.orders (profile_id) WHERE status = 'pending';

CREATE FUNCTION public.test_lock_pending_order_item()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    owner_id uuid;
    attempt_id uuid;
    order_status text;
BEGIN
    SELECT profile_id, payment_attempt_id, status
    INTO owner_id, attempt_id, order_status
    FROM public.orders WHERE id = NEW.order_id FOR SHARE;
    IF NOT FOUND OR owner_id IS DISTINCT FROM auth.uid()
       OR attempt_id IS NOT NULL OR order_status <> 'pending' THEN
        RAISE EXCEPTION 'Order is unavailable';
    END IF;
    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION public.test_lock_pending_order_item() FROM PUBLIC, anon, authenticated;
CREATE TRIGGER test_guard_pending_order_item
    BEFORE INSERT ON public.order_items
    FOR EACH ROW EXECUTE FUNCTION public.test_lock_pending_order_item();
