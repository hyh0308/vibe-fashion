CREATE OR REPLACE VIEW public.product_colors
WITH (security_invoker = true)
AS
SELECT DISTINCT product_id, color
FROM public.product_options;

REVOKE ALL ON public.product_colors FROM PUBLIC;
GRANT SELECT ON public.product_colors TO anon, authenticated;
