ALTER TABLE public.orders ADD COLUMN shipping_memo text;
GRANT UPDATE (shipping_memo) ON public.orders TO vibe_checkout;

CREATE FUNCTION public.checkout_cart(recipient text, phone text, address text, memo text)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    result text;
BEGIN
    IF length(coalesce(memo, '')) > 500 THEN
        RAISE EXCEPTION 'Invalid delivery memo';
    END IF;
    result := public.checkout_cart(recipient, phone, address);
    UPDATE public.orders
    SET shipping_memo = NULLIF(btrim(memo), '')
    WHERE profile_id = public.checkout_uid() AND order_number = result;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Order not found';
    END IF;
    RETURN result;
END;
$$;

GRANT CREATE ON SCHEMA public TO vibe_checkout;
ALTER FUNCTION public.checkout_cart(text, text, text, text) OWNER TO vibe_checkout;
REVOKE CREATE ON SCHEMA public FROM vibe_checkout;
REVOKE ALL ON FUNCTION public.checkout_cart(text, text, text, text) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.checkout_cart(text, text, text, text) TO authenticated;
