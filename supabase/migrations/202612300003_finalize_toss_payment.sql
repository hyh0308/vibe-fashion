-- Apply only to the isolated test database.
ALTER TABLE public.orders
    ADD COLUMN IF NOT EXISTS paid_at timestamptz;

CREATE OR REPLACE FUNCTION public.finalize_toss_payment(
    p_order_id uuid,
    p_profile_id uuid,
    p_payment_key text,
    p_amount numeric,
    p_shipping_memo text
)
RETURNS TABLE(order_id uuid, order_status text)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    v_order public.orders%ROWTYPE;
    v_item record;
    v_stock_item record;
    v_item_count integer;
    v_processed_count integer := 0;
    v_cart_id uuid;
    v_cart_quantity integer;
    v_item_total numeric;
    v_shipping_fee numeric;
    v_total numeric;
    v_updated integer;
BEGIN
    IF p_order_id IS NULL OR p_profile_id IS NULL OR p_payment_key IS NULL
       OR btrim(p_payment_key) = '' OR length(p_payment_key) > 200
       OR p_amount IS NULL OR p_amount <= 0 OR p_amount <> trunc(p_amount)
       OR length(coalesce(p_shipping_memo, '')) > 500 THEN
        RAISE EXCEPTION '잘못된 결제 정보입니다.';
    END IF;

    SELECT o.* INTO v_order
    FROM public.orders AS o
    WHERE o.id = p_order_id
    FOR UPDATE;
    IF NOT FOUND OR v_order.profile_id IS DISTINCT FROM p_profile_id THEN
        RAISE EXCEPTION '주문을 찾을 수 없거나 주문 소유자가 다릅니다.';
    END IF;

    IF v_order.status = 'paid'
       AND v_order.toss_payment_key = p_payment_key
       AND v_order.total_amount = p_amount THEN
        RETURN QUERY SELECT v_order.id, v_order.status;
        RETURN;
    END IF;
    IF v_order.status <> 'pending'
       OR v_order.payment_attempt_id IS NOT NULL
       OR v_order.toss_payment_key IS NOT NULL
       OR v_order.total_amount <> 0
       OR v_order.shipping_fee <> 0 THEN
        RAISE EXCEPTION '주문이 결제를 진행할 수 있는 상태가 아닙니다.';
    END IF;

    SELECT count(*) INTO v_item_count
    FROM public.order_items AS oi
    WHERE oi.order_id = p_order_id;
    IF v_item_count < 1 OR v_item_count > 100 THEN
        RAISE EXCEPTION '주문 상품을 확인할 수 없습니다.';
    END IF;

    SELECT sum(oi.price * oi.quantity) INTO v_item_total
    FROM public.order_items AS oi
    WHERE oi.order_id = p_order_id;
    v_shipping_fee := CASE WHEN v_item_total >= 50000 THEN 0 ELSE 3000 END;
    v_total := v_item_total + v_shipping_fee;
    IF v_total IS DISTINCT FROM p_amount THEN
        RAISE EXCEPTION '주문 상세 합계가 결제 금액과 일치하지 않습니다.';
    END IF;

    PERFORM 1
    FROM public.products AS p
    JOIN (
        SELECT DISTINCT oi.product_id
        FROM public.order_items AS oi
        WHERE oi.order_id = p_order_id
    ) AS item_products ON item_products.product_id = p.id
    ORDER BY p.id
    FOR UPDATE OF p;

    PERFORM 1
    FROM public.product_options AS opt
    JOIN (
        SELECT DISTINCT oi.option_id
        FROM public.order_items AS oi
        WHERE oi.order_id = p_order_id
    ) AS item_options ON item_options.option_id = opt.id
    ORDER BY opt.id
    FOR UPDATE OF opt;

    PERFORM 1
    FROM public.carts AS c
    JOIN (
        SELECT DISTINCT oi.product_id, oi.option_id
        FROM public.order_items AS oi
        WHERE oi.order_id = p_order_id
    ) AS order_options
      ON order_options.product_id = c.product_id
     AND order_options.option_id = c.option_id
    WHERE c.profile_id = p_profile_id
    ORDER BY c.id
    FOR UPDATE OF c;

    FOR v_item IN
        SELECT
            oi.product_id,
            oi.option_id,
            oi.product_name,
            oi.color,
            oi.size,
            oi.quantity,
            oi.price,
            p.name AS current_product_name,
            p.is_active,
            coalesce(p.sale_price, p.price) + opt.additional_price AS current_price,
            opt.product_id AS option_product_id,
            opt.color AS current_color,
            opt.size AS current_size,
            opt.id AS matched_option_id
        FROM public.order_items AS oi
        LEFT JOIN public.products AS p ON p.id = oi.product_id
        LEFT JOIN public.product_options AS opt
          ON opt.id = oi.option_id AND opt.product_id = oi.product_id
        WHERE oi.order_id = p_order_id
        ORDER BY oi.option_id, oi.id
    LOOP
        IF v_item.is_active IS DISTINCT FROM true
           OR v_item.option_product_id IS DISTINCT FROM v_item.product_id
           OR v_item.matched_option_id IS NULL
           OR v_item.current_product_name IS DISTINCT FROM v_item.product_name
           OR v_item.current_color IS DISTINCT FROM v_item.color
           OR v_item.current_size IS DISTINCT FROM v_item.size
           OR v_item.quantity IS NULL
           OR v_item.quantity NOT BETWEEN 1 AND 99
           OR v_item.current_price IS DISTINCT FROM v_item.price THEN
            RAISE EXCEPTION '주문 상품, 가격 또는 재고가 변경되었습니다.';
        END IF;

        v_processed_count := v_processed_count + 1;
    END LOOP;

    IF v_processed_count <> v_item_count THEN
        RAISE EXCEPTION '주문 상품 또는 장바구니를 확인할 수 없습니다.';
    END IF;

    FOR v_stock_item IN
        SELECT oi.option_id, oi.product_id, sum(oi.quantity)::integer AS quantity
        FROM public.order_items AS oi
        WHERE oi.order_id = p_order_id
        GROUP BY oi.option_id, oi.product_id
        ORDER BY oi.option_id
    LOOP
        IF v_stock_item.quantity NOT BETWEEN 1 AND 99 THEN
            RAISE EXCEPTION '상품 수량을 확인할 수 없습니다.';
        END IF;

        SELECT c.id, c.quantity INTO v_cart_id, v_cart_quantity
        FROM public.carts AS c
        WHERE c.profile_id = p_profile_id
          AND c.product_id = v_stock_item.product_id
          AND c.option_id = v_stock_item.option_id
        FOR UPDATE;
        IF NOT FOUND OR v_cart_quantity IS DISTINCT FROM v_stock_item.quantity THEN
            RAISE EXCEPTION '장바구니 상품이 변경되었습니다.';
        END IF;

        UPDATE public.product_options AS opt
        SET stock = opt.stock - v_stock_item.quantity
        WHERE opt.id = v_stock_item.option_id
          AND opt.product_id = v_stock_item.product_id
          AND opt.stock >= v_stock_item.quantity;
        GET DIAGNOSTICS v_updated = ROW_COUNT;
        IF v_updated <> 1 THEN
            RAISE EXCEPTION '상품 재고가 부족합니다.';
        END IF;

        DELETE FROM public.carts AS c
        WHERE c.id = v_cart_id
          AND c.profile_id = p_profile_id
          AND c.option_id = v_stock_item.option_id
          AND c.quantity = v_stock_item.quantity;
        GET DIAGNOSTICS v_updated = ROW_COUNT;
        IF v_updated <> 1 THEN
            RAISE EXCEPTION '장바구니 상품이 변경되었습니다.';
        END IF;
    END LOOP;

    UPDATE public.orders AS o
    SET total_amount = v_total,
        shipping_fee = v_shipping_fee,
        shipping_memo = nullif(btrim(p_shipping_memo), ''),
        toss_payment_key = p_payment_key,
        paid_at = now(),
        status = 'paid'
    WHERE o.id = p_order_id
      AND o.profile_id = p_profile_id
      AND o.status = 'pending'
      AND o.total_amount = 0
      AND o.shipping_fee = 0;
    GET DIAGNOSTICS v_updated = ROW_COUNT;
    IF v_updated <> 1 THEN
        RAISE EXCEPTION '주문 상태를 결제 완료로 변경하지 못했습니다.';
    END IF;

    RETURN QUERY SELECT p_order_id, 'paid'::text;
END;
$$;

REVOKE ALL ON FUNCTION public.finalize_toss_payment(uuid, uuid, text, numeric, text)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.finalize_toss_payment(uuid, uuid, text, numeric, text)
    TO service_role;
