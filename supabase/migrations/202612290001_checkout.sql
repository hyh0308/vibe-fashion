-- The checkout role cannot log in or bypass RLS. Only this function uses it.
CREATE ROLE vibe_checkout NOLOGIN NOBYPASSRLS;
GRANT vibe_checkout TO CURRENT_USER WITH SET TRUE;
GRANT USAGE ON SCHEMA public TO vibe_checkout;
CREATE FUNCTION public.checkout_uid() RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT auth.uid() $$;
REVOKE ALL ON FUNCTION public.checkout_uid() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.checkout_uid() TO vibe_checkout;
GRANT SELECT ON public.products, public.product_options TO vibe_checkout;
GRANT UPDATE (stock) ON public.product_options TO vibe_checkout;
GRANT SELECT, DELETE ON public.carts TO vibe_checkout;
GRANT UPDATE (quantity) ON public.carts TO vibe_checkout;
GRANT SELECT, INSERT ON public.orders TO vibe_checkout;
GRANT UPDATE (total_amount, shipping_fee) ON public.orders TO vibe_checkout;
GRANT SELECT, INSERT ON public.order_items TO vibe_checkout;

CREATE POLICY checkout_products ON public.products FOR SELECT TO vibe_checkout
    USING (is_active);
CREATE POLICY checkout_options_read ON public.product_options FOR SELECT TO vibe_checkout
    USING (EXISTS (SELECT 1 FROM public.products p WHERE p.id = product_id AND p.is_active));
CREATE POLICY checkout_options_stock ON public.product_options FOR UPDATE TO vibe_checkout
    USING (EXISTS (SELECT 1 FROM public.products p WHERE p.id = product_id AND p.is_active))
    WITH CHECK (EXISTS (SELECT 1 FROM public.products p WHERE p.id = product_id AND p.is_active));
CREATE POLICY checkout_carts ON public.carts FOR ALL TO vibe_checkout
    USING (profile_id = public.checkout_uid()) WITH CHECK (profile_id = public.checkout_uid());
CREATE POLICY checkout_orders ON public.orders FOR ALL TO vibe_checkout
    USING (profile_id = public.checkout_uid()) WITH CHECK (profile_id = public.checkout_uid() AND status = 'pending');
CREATE POLICY checkout_order_items ON public.order_items FOR ALL TO vibe_checkout
    USING (EXISTS (SELECT 1 FROM public.orders o WHERE o.id = order_id AND o.profile_id = public.checkout_uid()))
    WITH CHECK (EXISTS (SELECT 1 FROM public.orders o WHERE o.id = order_id AND o.profile_id = public.checkout_uid()));

REVOKE INSERT ON public.orders, public.order_items FROM authenticated, anon, PUBLIC;

CREATE FUNCTION public.checkout_cart(recipient text, phone text, address text)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    current_user_id uuid := public.checkout_uid();
    item record;
    order_id uuid;
    order_number text := gen_random_uuid()::text;
    cart_ids uuid[] := ARRAY[]::uuid[];
    subtotal numeric := 0;
    fee numeric;
    updated integer;
BEGIN
    IF current_user_id IS NULL THEN
        RAISE EXCEPTION 'Authentication required';
    END IF;
    IF length(btrim(coalesce(recipient, ''))) = 0 OR
       length(btrim(coalesce(phone, ''))) = 0 OR
       length(btrim(coalesce(address, ''))) = 0 OR
       length(recipient) > 200 OR length(phone) > 100 OR length(address) > 2000 THEN
        RAISE EXCEPTION 'Invalid delivery details';
    END IF;

    INSERT INTO public.orders (profile_id, order_number, recipient_name, recipient_phone, shipping_address)
    VALUES (current_user_id, order_number, recipient, phone, address)
    RETURNING id INTO order_id;

    FOR item IN
        SELECT c.id AS cart_id, c.quantity, p.id AS product_id, p.name,
               o.id AS option_id, o.color, o.size,
               coalesce(p.sale_price, p.price) + o.additional_price AS unit_price
        FROM public.carts c
        JOIN public.products p ON p.id = c.product_id AND p.is_active
        JOIN public.product_options o ON o.id = c.option_id AND o.product_id = p.id
        WHERE c.profile_id = current_user_id
        ORDER BY o.id
        FOR UPDATE OF c
    LOOP
        IF item.quantity < 1 OR item.quantity > 99 OR cardinality(cart_ids) >= 100 THEN
            RAISE EXCEPTION 'Invalid cart quantity';
        END IF;
        UPDATE public.product_options
        SET stock = stock - item.quantity
        WHERE id = item.option_id AND product_id = item.product_id AND stock >= item.quantity;
        GET DIAGNOSTICS updated = ROW_COUNT;
        IF updated <> 1 THEN
            RAISE EXCEPTION 'Insufficient stock';
        END IF;
        INSERT INTO public.order_items (order_id, product_id, option_id, product_name, color, size, quantity, price)
        VALUES (order_id, item.product_id, item.option_id, item.name, item.color, item.size, item.quantity, item.unit_price);
        subtotal := subtotal + item.unit_price * item.quantity;
        cart_ids := array_append(cart_ids, item.cart_id);
    END LOOP;

    IF cardinality(cart_ids) = 0 OR (
        SELECT count(*) FROM public.carts WHERE profile_id = current_user_id AND id = ANY(cart_ids)
    ) <> (
        SELECT count(*) FROM public.carts WHERE profile_id = current_user_id
    ) THEN
        RAISE EXCEPTION 'Cart is empty or contains unavailable products';
    END IF;
    fee := CASE WHEN subtotal >= 50000 THEN 0 ELSE 3000 END;
    UPDATE public.orders SET total_amount = subtotal + fee, shipping_fee = fee
    WHERE id = order_id AND profile_id = current_user_id;
    DELETE FROM public.carts WHERE profile_id = current_user_id AND id = ANY(cart_ids);
    RETURN order_number;
END;
$$;

GRANT CREATE ON SCHEMA public TO vibe_checkout;
ALTER FUNCTION public.checkout_cart(text, text, text) OWNER TO vibe_checkout;
REVOKE CREATE ON SCHEMA public FROM vibe_checkout;
REVOKE ALL ON FUNCTION public.checkout_cart(text, text, text) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.checkout_cart(text, text, text) TO authenticated;
