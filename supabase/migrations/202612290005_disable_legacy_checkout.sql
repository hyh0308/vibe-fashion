-- Apply only to an isolated test database.
REVOKE EXECUTE ON FUNCTION public.checkout_cart(text, text, text)
    FROM PUBLIC, anon, authenticated;
