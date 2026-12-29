CREATE UNIQUE INDEX IF NOT EXISTS refunds_one_requested_per_order
    ON public.refunds (order_id) WHERE status = 'requested';

REVOKE INSERT ON public.refunds FROM PUBLIC, anon, authenticated;
GRANT INSERT (profile_id, order_id, category, reason) ON public.refunds TO authenticated;

CREATE POLICY refund_requests_insert ON public.refunds FOR INSERT TO authenticated
    WITH CHECK (
        profile_id = auth.uid()
        AND status = 'requested' AND amount = 0
        AND category IN ('단순변심', '상품불량', '배송오류', '사이즈불일치', '기타')
        AND length(btrim(reason)) BETWEEN 1 AND 1000
        AND reason ~ '[^[:space:]]'
        AND EXISTS (
            SELECT 1 FROM public.orders o
            WHERE o.id = refunds.order_id AND o.profile_id = auth.uid()
              AND o.status = 'delivered'
        )
    );
CREATE POLICY refund_requests_insert_restriction ON public.refunds AS RESTRICTIVE
    FOR INSERT TO authenticated WITH CHECK (
        profile_id = auth.uid()
        AND status = 'requested' AND amount = 0
        AND category IN ('단순변심', '상품불량', '배송오류', '사이즈불일치', '기타')
        AND length(btrim(reason)) BETWEEN 1 AND 1000
        AND reason ~ '[^[:space:]]'
        AND EXISTS (
            SELECT 1 FROM public.orders o
            WHERE o.id = refunds.order_id AND o.profile_id = auth.uid()
              AND o.status = 'delivered'
        )
    );

DROP FUNCTION IF EXISTS public.request_order_refund(uuid, text);
CREATE FUNCTION public.finalize_order_refund(p_order_id uuid, p_refund_id uuid)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    current_user_id uuid := auth.uid();
    shipping numeric;
    refund_category text;
    item_count bigint;
    item_amount numeric;
    invalid_items boolean;
BEGIN
    IF current_user_id IS NULL THEN
        RETURN false;
    END IF;
    SELECT shipping_fee INTO shipping FROM public.orders
    WHERE id = p_order_id AND profile_id = current_user_id AND status = 'delivered'
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN false;
    END IF;

    SELECT category INTO refund_category FROM public.refunds
    WHERE id = p_refund_id AND order_id = p_order_id
      AND profile_id = current_user_id AND status = 'requested'
    FOR UPDATE;
    IF NOT FOUND OR refund_category NOT IN
       ('단순변심', '상품불량', '배송오류', '사이즈불일치', '기타') THEN
        RETURN false;
    END IF;

    PERFORM 1 FROM public.order_items WHERE order_id = p_order_id FOR SHARE;
    SELECT count(*), sum(price * quantity),
           bool_or(price IS NULL OR price < 0 OR price::text IN ('NaN', 'Infinity', '-Infinity')
                   OR quantity IS NULL OR quantity <= 0)
    INTO item_count, item_amount, invalid_items
    FROM public.order_items WHERE order_id = p_order_id;
    IF item_count = 0 OR invalid_items OR item_amount IS NULL OR item_amount < 0
       OR item_amount::text IN ('NaN', 'Infinity', '-Infinity')
       OR shipping IS NULL OR shipping < 0 OR shipping::text IN ('NaN', 'Infinity', '-Infinity') THEN
        RAISE EXCEPTION 'Refund amount cannot be calculated';
    END IF;
    IF refund_category IN ('상품불량', '배송오류') THEN
        item_amount := item_amount + shipping;
    END IF;

    UPDATE public.refunds SET amount = item_amount WHERE id = p_refund_id;
    UPDATE public.orders SET status = 'refund_requested' WHERE id = p_order_id;
    RETURN true;
END;
$$;
REVOKE ALL ON FUNCTION public.finalize_order_refund(uuid, uuid) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.finalize_order_refund(uuid, uuid) TO authenticated;
