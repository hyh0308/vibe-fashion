CREATE TABLE IF NOT EXISTS public.refunds (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id uuid NOT NULL REFERENCES public.orders(id) ON DELETE CASCADE,
    profile_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    category text NOT NULL,
    reason text NOT NULL,
    amount numeric NOT NULL DEFAULT 0 CHECK (amount >= 0),
    status text NOT NULL DEFAULT 'requested',
    admin_memo text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE public.refunds ENABLE ROW LEVEL SECURITY;
GRANT SELECT ON public.refunds TO authenticated;
DROP POLICY IF EXISTS refund_requests_select_own ON public.refunds;
CREATE POLICY refund_requests_select_own ON public.refunds FOR SELECT TO authenticated
    USING (profile_id = auth.uid());

REVOKE INSERT ON public.refunds FROM PUBLIC, anon, authenticated;
DO $$
DECLARE
    columns text;
BEGIN
    SELECT string_agg(quote_ident(attname), ', ' ORDER BY attnum)
    INTO columns FROM pg_attribute
    WHERE attrelid = 'public.refunds'::regclass AND attnum > 0 AND NOT attisdropped;
    EXECUTE format('REVOKE INSERT (%s) ON public.refunds FROM PUBLIC, anon, authenticated', columns);
END;
$$;

CREATE OR REPLACE FUNCTION public.request_order_refund(p_order_id uuid, p_reason text)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    current_user_id uuid := auth.uid();
    requested_amount numeric;
BEGIN
    IF current_user_id IS NULL THEN
        RETURN false;
    END IF;
    IF length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 1 AND 1000 THEN
        RAISE EXCEPTION 'Invalid refund reason' USING ERRCODE = '22023';
    END IF;

    UPDATE public.orders SET status = 'refund_requested'
    WHERE id = p_order_id AND profile_id = current_user_id AND status = 'delivered'
    RETURNING total_amount INTO requested_amount;
    IF NOT FOUND THEN
        RETURN false;
    END IF;

    INSERT INTO public.refunds (order_id, profile_id, category, reason, amount, status)
    VALUES (p_order_id, current_user_id, '기타', btrim(p_reason), requested_amount, 'requested');
    RETURN true;
END;
$$;
REVOKE ALL ON FUNCTION public.request_order_refund(uuid, text) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.request_order_refund(uuid, text) TO authenticated;
