CREATE OR REPLACE FUNCTION public.admin_products()
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    result jsonb;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.profiles WHERE id = auth.uid() AND role = 'admin'
    ) THEN
        RAISE EXCEPTION 'Administrator access required' USING ERRCODE = '42501';
    END IF;

    SELECT coalesce(jsonb_agg(jsonb_build_object(
        'name', p.name,
        'category', c.name,
        'price', p.price::text,
        'stock', coalesce(options.stock, 0),
        'is_active', p.is_active
    ) ORDER BY p.name, p.id), '[]'::jsonb)
    INTO result
    FROM public.products p
    LEFT JOIN public.categories c ON c.id = p.category_id
    LEFT JOIN (
        SELECT product_id, sum(stock) AS stock
        FROM public.product_options
        GROUP BY product_id
    ) options ON options.product_id = p.id;
    RETURN result;
END;
$$;
REVOKE ALL ON FUNCTION public.admin_products() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.admin_products() TO authenticated;
