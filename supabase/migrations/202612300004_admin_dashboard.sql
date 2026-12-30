BEGIN;

REVOKE UPDATE ON public.profiles FROM PUBLIC, anon, authenticated;
DO $$
DECLARE
    columns text;
BEGIN
    SELECT string_agg(quote_ident(attname), ', ' ORDER BY attnum)
    INTO columns FROM pg_attribute
    WHERE attrelid = 'public.profiles'::regclass AND attnum > 0 AND NOT attisdropped;
    EXECUTE format('REVOKE UPDATE (%s) ON public.profiles FROM PUBLIC, anon, authenticated', columns);
END;
$$;
GRANT UPDATE (full_name, phone) ON public.profiles TO authenticated;

CREATE OR REPLACE FUNCTION public.admin_dashboard()
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    day_start timestamptz := (now() AT TIME ZONE 'Asia/Seoul')::date::timestamp AT TIME ZONE 'Asia/Seoul';
    day_end timestamptz := ((now() AT TIME ZONE 'Asia/Seoul')::date + 1)::timestamp AT TIME ZONE 'Asia/Seoul';
    result jsonb;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.profiles WHERE id = auth.uid() AND role = 'admin'
    ) THEN
        RAISE EXCEPTION 'Administrator access required' USING ERRCODE = '42501';
    END IF;

    SELECT jsonb_build_object(
        'today_orders', (SELECT count(*) FROM public.orders
            WHERE created_at >= day_start AND created_at < day_end AND status <> 'cancelled'),
        'today_sales', (SELECT coalesce(sum(total_amount), 0)::text FROM public.orders
            WHERE created_at >= day_start AND created_at < day_end
              AND status IN ('paid', 'preparing', 'shipped', 'delivered')),
        'pending_refunds', (SELECT count(*) FROM public.refunds WHERE status = 'requested'),
        'total_members', (SELECT count(*) FROM public.profiles),
        'recent_orders', coalesce((
            SELECT jsonb_agg(jsonb_build_object(
                'order_number', recent.order_number,
                'customer_email', recent.email,
                'total_amount', recent.total_amount::text,
                'status', recent.status,
                'created_at', to_char(recent.created_at AT TIME ZONE 'Asia/Seoul', 'YYYY-MM-DD HH24:MI')
            ) ORDER BY recent.created_at DESC, recent.id DESC)
            FROM (
                SELECT o.id, o.order_number, p.email, o.total_amount, o.status, o.created_at
                FROM public.orders o LEFT JOIN public.profiles p ON p.id = o.profile_id
                ORDER BY o.created_at DESC, o.id DESC LIMIT 5
            ) recent
        ), '[]'::jsonb)
    ) INTO result;
    RETURN result;
END;
$$;
REVOKE ALL ON FUNCTION public.admin_dashboard() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.admin_dashboard() TO authenticated;

COMMIT;
