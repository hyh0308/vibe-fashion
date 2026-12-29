-- Explicitly enabled unpaid orders only; these are not real payments.
ALTER TABLE public.orders ADD COLUMN IF NOT EXISTS shipping_memo text;
ALTER TABLE public.orders ADD COLUMN IF NOT EXISTS payment_attempt_id uuid;
ALTER TABLE public.orders DROP CONSTRAINT IF EXISTS orders_status_check;
ALTER TABLE public.orders ADD CONSTRAINT orders_status_check CHECK (
    status IN ('pending', 'paid', 'preparing', 'shipped', 'delivered',
               'refund_requested', 'refunded', 'cancelled', 'unpaid')
);

CREATE UNIQUE INDEX IF NOT EXISTS unpaid_one_pending_order_per_user
    ON public.orders (profile_id) WHERE status = 'pending';

REVOKE INSERT ON public.orders, public.order_items FROM PUBLIC, anon, authenticated;
GRANT INSERT (profile_id, order_number, shipping_address, recipient_name, recipient_phone)
    ON public.orders TO authenticated;
GRANT INSERT (order_id, product_id, option_id, product_name, color, size, quantity, price)
    ON public.order_items TO authenticated;

CREATE POLICY unpaid_order_restriction ON public.orders AS RESTRICTIVE
    FOR INSERT TO authenticated
    WITH CHECK (profile_id = auth.uid() AND status = 'pending' AND total_amount = 0 AND shipping_fee = 0);
CREATE POLICY unpaid_item_restriction ON public.order_items AS RESTRICTIVE
    FOR INSERT TO authenticated WITH CHECK (
        EXISTS (
            SELECT 1 FROM public.orders ord
            JOIN public.carts cart ON cart.profile_id = ord.profile_id
            JOIN public.products product ON product.id = cart.product_id
            JOIN public.product_options opt ON opt.id = cart.option_id AND opt.product_id = product.id
            WHERE ord.id = order_items.order_id AND ord.profile_id = auth.uid()
              AND ord.status = 'pending' AND product.is_active
              AND order_items.product_id = product.id AND order_items.option_id = opt.id
              AND order_items.product_name = product.name
              AND order_items.color IS NOT DISTINCT FROM opt.color
              AND order_items.size IS NOT DISTINCT FROM opt.size
              AND order_items.quantity = cart.quantity
              AND cart.quantity BETWEEN 1 AND 99 AND cart.quantity <= opt.stock
              AND order_items.price = coalesce(product.sale_price, product.price) + opt.additional_price
        )
    );

CREATE FUNCTION public.unpaid_lock_pending_order_item()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    owner_id uuid;
    attempt_id uuid;
    order_status text;
BEGIN
    SELECT profile_id, payment_attempt_id, status INTO owner_id, attempt_id, order_status
    FROM public.orders WHERE id = NEW.order_id FOR SHARE;
    IF NOT FOUND OR owner_id IS DISTINCT FROM auth.uid()
       OR attempt_id IS NOT NULL OR order_status <> 'pending' THEN
        RAISE EXCEPTION 'Order is unavailable';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.unpaid_lock_pending_order_item() FROM PUBLIC, anon, authenticated;
CREATE TRIGGER unpaid_guard_pending_order_item BEFORE INSERT ON public.order_items
    FOR EACH ROW EXECUTE FUNCTION public.unpaid_lock_pending_order_item();

CREATE OR REPLACE FUNCTION public.create_pending_order(recipient text, phone text, address text)
RETURNS TABLE(order_id uuid, order_number text)
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
DECLARE
    current_user_id uuid := auth.uid();
    snapshot jsonb;
    item jsonb;
    new_order_id uuid;
    new_order_number text;
BEGIN
    IF current_user_id IS NULL THEN
        RAISE EXCEPTION 'ORDER_AUTH_REQUIRED';
    END IF;
    SELECT coalesce(jsonb_agg(jsonb_build_object(
        'product_id', cart.product_id, 'option_id', opt.id,
        'product_name', product.name, 'is_active', product.is_active,
        'color', opt.color, 'size', opt.size, 'quantity', cart.quantity,
        'price', coalesce(product.sale_price, product.price) + opt.additional_price,
        'stock', opt.stock
    ) ORDER BY cart.id), '[]'::jsonb) INTO snapshot
    FROM public.carts cart
    LEFT JOIN public.products product ON product.id = cart.product_id
    LEFT JOIN public.product_options opt ON opt.id = cart.option_id AND opt.product_id = product.id
    WHERE cart.profile_id = current_user_id;

    IF jsonb_array_length(snapshot) = 0 THEN
        RAISE EXCEPTION 'ORDER_EMPTY_CART';
    END IF;
    IF length(btrim(coalesce(recipient, ''))) NOT BETWEEN 1 AND 200
       OR coalesce(phone, '') !~ '^010-[0-9]{4}-[0-9]{4}$'
       OR length(btrim(coalesce(address, ''))) NOT BETWEEN 5 AND 2000 THEN
        RAISE EXCEPTION 'ORDER_INVALID_DELIVERY';
    END IF;
    IF jsonb_array_length(snapshot) > 100 THEN
        RAISE EXCEPTION 'ORDER_INVALID_CART';
    END IF;
    FOR item IN SELECT value FROM jsonb_array_elements(snapshot) LOOP
        IF NOT coalesce((item->>'is_active')::boolean, false)
           OR item->>'option_id' IS NULL OR item->>'price' IS NULL
           OR (item->>'quantity')::integer NOT BETWEEN 1 AND 99
           OR (item->>'quantity')::integer > coalesce((item->>'stock')::integer, 0) THEN
            RAISE EXCEPTION 'ORDER_INVALID_CART';
        END IF;
    END LOOP;

    new_order_number := gen_random_uuid()::text;
    INSERT INTO public.orders (profile_id, order_number, shipping_address, recipient_name, recipient_phone)
    VALUES (current_user_id, new_order_number, btrim(address), btrim(recipient), phone)
    RETURNING id INTO new_order_id;
    INSERT INTO public.order_items (order_id, product_id, option_id, product_name, color, size, quantity, price)
    SELECT new_order_id, entry.product_id, entry.option_id, entry.product_name,
           entry.color, entry.size, entry.quantity, entry.price
    FROM jsonb_to_recordset(snapshot) AS entry(
        product_id uuid, option_id uuid, product_name text,
        color text, size text, quantity integer, price numeric
    );
    RETURN QUERY SELECT new_order_id, new_order_number;
END;
$$;
REVOKE ALL ON FUNCTION public.create_pending_order(text, text, text) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.create_pending_order(text, text, text) TO authenticated;
