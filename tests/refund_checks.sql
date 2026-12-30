-- Run only against the dedicated test database; all fixture changes are rolled back.
BEGIN;
CREATE TEMP TABLE refund_cases (
    order_id uuid, owner_id uuid, category text, expected numeric, with_item boolean
) ON COMMIT DROP;
INSERT INTO refund_cases
SELECT gen_random_uuid(), p.id, c.category, c.expected, c.with_item
FROM (SELECT id FROM public.profiles LIMIT 1) p
CROSS JOIN (VALUES
    ('단순변심', 25000::numeric, true),
    ('상품불량', 28000::numeric, true),
    ('배송오류', 28000::numeric, true),
    ('사이즈불일치', 25000::numeric, true),
    ('기타', 25000::numeric, true),
    ('기타', 10000::numeric, false)
) c(category, expected, with_item);
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM refund_cases) THEN
        RAISE EXCEPTION 'No test profile';
    END IF;
    PERFORM set_config('request.jwt.claim.sub', (SELECT owner_id::text FROM refund_cases LIMIT 1), true);
END $$;

SET LOCAL session_replication_role = 'replica';
INSERT INTO public.orders (id, profile_id, order_number, status, total_amount, shipping_fee,
                           shipping_address, recipient_name, recipient_phone)
SELECT order_id, owner_id, 'refund-test-' || order_id, 'delivered', 28000, 3000,
       'test', 'test', 'test' FROM refund_cases;
INSERT INTO public.order_items (order_id, product_name, quantity, price)
SELECT order_id, 'test A', 2, 10000 FROM refund_cases WHERE with_item;
INSERT INTO public.order_items (order_id, product_name, quantity, price)
SELECT order_id, 'test B', 1, 5000 FROM refund_cases WHERE with_item;
UPDATE public.orders SET status = 'paid'
WHERE id = (SELECT order_id FROM refund_cases WHERE with_item ORDER BY category LIMIT 1);
SET LOCAL session_replication_role = 'origin';
GRANT SELECT ON refund_cases TO authenticated;
SET LOCAL ROLE authenticated;

DO $$
DECLARE c record; rid uuid; actual numeric; state text;
BEGIN
    BEGIN
        INSERT INTO public.refunds (order_id, profile_id, category, reason)
        SELECT order_id, owner_id, 'invalid', 'reason' FROM refund_cases LIMIT 1;
        RAISE EXCEPTION 'Invalid category accepted';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
    INSERT INTO public.refunds (order_id, profile_id, category, reason)
    SELECT order_id, owner_id, category, 'reason' FROM refund_cases;
    IF has_column_privilege('authenticated', 'public.refunds', 'amount', 'INSERT') THEN
        RAISE EXCEPTION 'Refund amount can be forged';
    END IF;
    BEGIN
        INSERT INTO public.refunds (order_id, profile_id, category, reason)
        SELECT order_id, owner_id, category, 'duplicate' FROM refund_cases LIMIT 1;
        RAISE EXCEPTION 'Duplicate request accepted';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    SELECT * INTO c FROM refund_cases WHERE with_item LIMIT 1;
    SELECT id INTO rid FROM public.refunds WHERE order_id = c.order_id;
    PERFORM set_config('request.jwt.claim.sub', gen_random_uuid()::text, true);
    IF public.finalize_order_refund(c.order_id, rid) THEN
        RAISE EXCEPTION 'Another user could finalize the refund';
    END IF;
    PERFORM set_config('request.jwt.claim.sub', c.owner_id::text, true);
    FOR c IN SELECT * FROM refund_cases WHERE with_item LOOP
        SELECT id INTO rid FROM public.refunds WHERE order_id = c.order_id;
        IF NOT public.finalize_order_refund(c.order_id, rid) THEN
            RAISE EXCEPTION 'Valid refund request rejected';
        END IF;
        SELECT amount INTO actual FROM public.refunds WHERE id = rid;
        SELECT status INTO state FROM public.orders WHERE id = c.order_id;
        IF actual IS DISTINCT FROM c.expected OR state <> 'refund_requested' THEN
            RAISE EXCEPTION 'Refund amount or status is incorrect';
        END IF;
        IF public.finalize_order_refund(c.order_id, rid) THEN
            RAISE EXCEPTION 'Repeat finalization accepted';
        END IF;
    END LOOP;
    SELECT * INTO c FROM refund_cases WHERE NOT with_item;
    SELECT id INTO rid FROM public.refunds WHERE order_id = c.order_id;
    BEGIN
        PERFORM public.finalize_order_refund(c.order_id, rid);
        RAISE EXCEPTION 'Missing items accepted';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'Refund amount cannot be calculated' THEN RAISE; END IF;
    END;
    SELECT amount INTO actual FROM public.refunds WHERE id = rid;
    SELECT status INTO state FROM public.orders WHERE id = c.order_id;
    IF actual <> 0 OR state <> 'delivered' THEN
        RAISE EXCEPTION 'Failed finalization changed the refund or order';
    END IF;
END $$;

RESET ROLE;
SET LOCAL session_replication_role = 'replica';
INSERT INTO public.order_items (order_id, product_name, quantity, price)
SELECT order_id, 'test retry', 1, 10000 FROM refund_cases WHERE NOT with_item;
SET LOCAL session_replication_role = 'origin';
SET LOCAL ROLE authenticated;
DO $$
DECLARE c record; rid uuid; actual numeric;
BEGIN
    SELECT * INTO c FROM refund_cases WHERE NOT with_item;
    SELECT id INTO rid FROM public.refunds WHERE order_id = c.order_id;
    IF NOT public.finalize_order_refund(c.order_id, rid) THEN
        RAISE EXCEPTION 'Retry of the existing refund failed';
    END IF;
    SELECT amount INTO actual FROM public.refunds WHERE id = rid;
    IF actual <> c.expected THEN RAISE EXCEPTION 'Retry amount is incorrect'; END IF;
END $$;
RESET ROLE;
ROLLBACK;
