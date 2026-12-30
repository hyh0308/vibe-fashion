BEGIN;

ALTER TABLE public.products
    ADD CONSTRAINT products_admin_price_valid CHECK (
        price > 0 AND price::text NOT IN ('NaN', 'Infinity', '-Infinity')
        AND (sale_price IS NULL OR (
            sale_price >= 0 AND sale_price <= price
            AND sale_price::text NOT IN ('NaN', 'Infinity', '-Infinity')
        ))
    ) NOT VALID;

CREATE OR REPLACE FUNCTION public.admin_create_product(
    p_name text,
    p_category_id bigint,
    p_price numeric,
    p_sale_price numeric,
    p_description text,
    p_image_url text
)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    product_id uuid;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.profiles WHERE id = auth.uid() AND role = 'admin'
    ) THEN
        RAISE EXCEPTION 'Administrator access required' USING ERRCODE = '42501';
    END IF;
    IF p_name IS NULL OR length(btrim(p_name)) NOT BETWEEN 1 AND 100
        OR p_description IS NULL OR length(btrim(p_description)) NOT BETWEEN 1 AND 5000
        OR p_image_url IS NULL OR length(p_image_url) > 2048
        OR p_image_url !~* '^https?://[^/[:space:]?#]+'
        OR p_image_url ~ '[[:space:]]'
        OR p_category_id IS NULL
        OR NOT EXISTS (SELECT 1 FROM public.categories WHERE id = p_category_id)
        OR p_price IS NULL OR p_price <= 0
        OR p_price::text IN ('NaN', 'Infinity', '-Infinity')
        OR (p_sale_price IS NOT NULL AND (
            p_sale_price < 0 OR p_sale_price > p_price
            OR p_sale_price::text IN ('NaN', 'Infinity', '-Infinity')
        ))
    THEN
        RAISE EXCEPTION 'Invalid product data' USING ERRCODE = '22023';
    END IF;

    INSERT INTO public.products (name, category_id, price, sale_price, description, thumbnail_url, is_active)
    VALUES (btrim(p_name), p_category_id, p_price, p_sale_price, btrim(p_description), p_image_url, true)
    RETURNING id INTO product_id;

    INSERT INTO public.product_images (product_id, image_url, is_representative, sort_order)
    VALUES (product_id, p_image_url, true, 0);

    RETURN product_id;
END;
$$;
REVOKE ALL ON FUNCTION public.admin_create_product(text, bigint, numeric, numeric, text, text)
    FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.admin_create_product(text, bigint, numeric, numeric, text, text)
    TO authenticated;

COMMIT;
