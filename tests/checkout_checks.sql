\set ON_ERROR_STOP on
SET ROLE authenticated;
SELECT set_config('request.jwt.claim.sub', '00000000-0000-0000-0000-000000000001', false);
DO $$
DECLARE reference text;
BEGIN
    IF (SELECT count(*) FROM public.carts) <> 1
       OR (SELECT count(*) FROM public.profiles) <> 1
       OR (SELECT category FROM public.refunds) <> 'A' THEN
        RAISE EXCEPTION 'User data RLS did not isolate users';
    END IF;
    reference := public.checkout_cart('Test', '010', 'Address');
    IF NOT EXISTS (
        SELECT 1 FROM public.orders
        WHERE order_number = reference AND total_amount = 32000 AND shipping_fee = 3000
    ) OR (SELECT count(*) FROM public.order_items) <> 1 OR (SELECT count(*) FROM public.carts) <> 0 THEN
        RAISE EXCEPTION 'Checkout result is incorrect';
    END IF;
    BEGIN
        INSERT INTO public.orders (profile_id, order_number, recipient_name, recipient_phone, shipping_address)
        VALUES (auth.uid(), 'direct', 'Test', '010', 'Address');
        RAISE EXCEPTION 'Direct order insert was allowed';
    EXCEPTION WHEN insufficient_privilege THEN
        NULL;
    END;
END $$;
SELECT set_config('request.jwt.claim.sub', '00000000-0000-0000-0000-000000000002', false);
DO $$
BEGIN
    IF (SELECT count(*) FROM public.orders) <> 0 OR (SELECT count(*) FROM public.order_items) <> 0
       OR (SELECT category FROM public.refunds) <> 'B' THEN
        RAISE EXCEPTION 'Order RLS did not isolate users';
    END IF;
    BEGIN
        PERFORM public.checkout_cart('Test', '010', 'Address');
        RAISE EXCEPTION 'Checkout should fail when stock is insufficient';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'Insufficient stock' THEN RAISE; END IF;
    END;
    IF (SELECT count(*) FROM public.orders) <> 0 OR (SELECT count(*) FROM public.carts) <> 1 THEN
        RAISE EXCEPTION 'Failed checkout was not rolled back';
    END IF;
END $$;
RESET ROLE;
DO $$
BEGIN
    IF (SELECT stock FROM public.product_options LIMIT 1) <> 2 THEN
        RAISE EXCEPTION 'Stock was not updated atomically';
    END IF;
    IF (SELECT rolbypassrls OR rolcanlogin FROM pg_roles WHERE rolname = 'vibe_checkout') THEN
        RAISE EXCEPTION 'Checkout role is overprivileged';
    END IF;
END $$;
