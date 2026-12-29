CREATE ROLE anon NOLOGIN;
CREATE ROLE authenticated NOLOGIN;
CREATE SCHEMA auth;
CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE
AS $$ SELECT nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$;
GRANT USAGE ON SCHEMA public, auth TO anon, authenticated;
GRANT EXECUTE ON FUNCTION auth.uid() TO anon, authenticated;

CREATE TABLE public.profiles (id uuid PRIMARY KEY);
CREATE TABLE public.products (
    id uuid PRIMARY KEY, name text NOT NULL, price numeric NOT NULL,
    sale_price numeric, is_active boolean NOT NULL
);
CREATE TABLE public.product_options (
    id uuid PRIMARY KEY, product_id uuid NOT NULL REFERENCES public.products,
    color text NOT NULL, size text NOT NULL, additional_price numeric NOT NULL,
    stock integer NOT NULL CHECK (stock >= 0), UNIQUE (id, product_id)
);
CREATE TABLE public.carts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), profile_id uuid NOT NULL REFERENCES public.profiles,
    product_id uuid NOT NULL, option_id uuid NOT NULL, quantity integer NOT NULL CHECK (quantity > 0),
    UNIQUE (profile_id, option_id),
    FOREIGN KEY (option_id, product_id) REFERENCES public.product_options (id, product_id)
);
CREATE TABLE public.orders (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), profile_id uuid REFERENCES public.profiles,
    order_number text UNIQUE NOT NULL, status text NOT NULL DEFAULT 'pending',
    total_amount numeric NOT NULL DEFAULT 0, shipping_fee numeric NOT NULL DEFAULT 0,
    recipient_name text NOT NULL, recipient_phone text NOT NULL, shipping_address text NOT NULL
);
CREATE TABLE public.order_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), order_id uuid NOT NULL REFERENCES public.orders,
    product_id uuid REFERENCES public.products, option_id uuid REFERENCES public.product_options,
    product_name text NOT NULL, color text, size text, quantity integer NOT NULL, price numeric NOT NULL
);
CREATE TABLE public.refunds (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), profile_id uuid NOT NULL REFERENCES public.profiles,
    category text NOT NULL, status text NOT NULL DEFAULT 'requested'
);
ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.refunds ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.products ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.product_options ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.carts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.order_items ENABLE ROW LEVEL SECURITY;
GRANT SELECT ON public.products, public.product_options TO authenticated;
GRANT SELECT ON public.profiles, public.refunds TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.carts, public.orders, public.order_items TO authenticated;
CREATE POLICY products_read ON public.products FOR SELECT TO authenticated USING (is_active);
CREATE POLICY own_profile ON public.profiles FOR SELECT TO authenticated USING (id = auth.uid());
CREATE POLICY own_refunds ON public.refunds FOR SELECT TO authenticated USING (profile_id = auth.uid());
CREATE POLICY options_read ON public.product_options FOR SELECT TO authenticated USING (true);
CREATE POLICY own_cart ON public.carts FOR ALL TO authenticated
    USING (profile_id = auth.uid()) WITH CHECK (profile_id = auth.uid());
CREATE POLICY own_orders ON public.orders FOR SELECT TO authenticated USING (profile_id = auth.uid());
CREATE POLICY own_orders_insert ON public.orders FOR INSERT TO authenticated
    WITH CHECK (profile_id = auth.uid() AND status = 'pending' AND total_amount = 0 AND shipping_fee = 0);
CREATE POLICY own_items ON public.order_items FOR SELECT TO authenticated
    USING (EXISTS (SELECT 1 FROM public.orders o WHERE o.id = order_id AND o.profile_id = auth.uid()));
CREATE POLICY own_items_insert ON public.order_items FOR INSERT TO authenticated
    WITH CHECK (EXISTS (SELECT 1 FROM public.orders o WHERE o.id = order_id AND o.profile_id = auth.uid()));

INSERT INTO public.profiles VALUES
('00000000-0000-0000-0000-000000000001'),
('00000000-0000-0000-0000-000000000002');
INSERT INTO public.refunds (profile_id, category) VALUES
('00000000-0000-0000-0000-000000000001', 'A'),
('00000000-0000-0000-0000-000000000002', 'B');
INSERT INTO public.products VALUES
('10000000-0000-0000-0000-000000000001', 'Test product', 29000, NULL, true);
INSERT INTO public.product_options VALUES
('20000000-0000-0000-0000-000000000001', '10000000-0000-0000-0000-000000000001', 'black', 'M', 0, 3);
INSERT INTO public.carts (profile_id, product_id, option_id, quantity) VALUES
('00000000-0000-0000-0000-000000000001', '10000000-0000-0000-0000-000000000001', '20000000-0000-0000-0000-000000000001', 1),
('00000000-0000-0000-0000-000000000002', '10000000-0000-0000-0000-000000000001', '20000000-0000-0000-0000-000000000001', 3);
