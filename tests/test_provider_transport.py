"""Synthetic transport checks; no browser process or provider network."""
from __future__ import annotations

import unittest

from family_rsvp import Hold
from provider_browser import PlaywrightPageFactory
from v01_integration import GuardedProvider


class Request:
    def __init__(self, url, method='GET', resource_type='document'):
        self.url, self.method, self.resource_type = url, method, resource_type


class Route:
    def __init__(self, url, method='GET', resource_type='document'):
        self.request = Request(url, method, resource_type)
        self.action = None

    def continue_(self):
        self.action = 'allowed'

    def abort(self):
        self.action = 'blocked'


class Context:
    def __init__(self):
        self.handler = None
        self.ws_handler = None
        self.options = None

    def route(self, pattern, handler):
        assert pattern == '**/*'
        self.handler = handler

    def route_web_socket(self, pattern, handler):
        assert pattern == '**/*'
        self.ws_handler = handler

    def new_page(self):
        return object()

    def close(self):
        pass


class Browser:
    def __init__(self, context):
        self.context = context

    def new_context(self, **kwargs):
        self.context.options = kwargs
        return self.context

    def close(self):
        pass


class Playwright:
    def __init__(self, context):
        self.chromium = self
        self.context = context

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def launch(self, **kwargs):
        return Browser(self.context)


class TransportTests(unittest.TestCase):
    URL = 'https://portal.example.invalid/personal/synthetic'

    def factory(self, context, *, read_only=True):
        return PlaywrightPageFactory(
            ('portal.example.invalid',), read_only=read_only,
            playwright_factory=lambda: Playwright(context))

    def test_read_only_get_navigation(self):
        context = Context()
        with self.factory(context)():
            route = Route(self.URL)
            context.handler(route)
            self.assertEqual(route.action, 'allowed')
            self.assertEqual(context.options['service_workers'], 'block')
            self.assertIsNotNone(context.ws_handler)

    def test_svenskalag_read_resources_and_js_save(self):
        context = Context()
        factory = PlaywrightPageFactory(
            ('portal.example.invalid',), read_only=True, allow_read_resources=True,
            playwright_factory=lambda: Playwright(context))
        blocked = Route('https://cdn.example.invalid/save', 'POST', 'fetch')
        with self.assertRaisesRegex(Hold, 'PROVIDER_READ_REQUIRES_WRITE'):
            with factory():
                for method in ('GET', 'HEAD'):
                    resource = Route('https://cdn.example.invalid/resource', method, 'other')
                    context.handler(resource)
                    self.assertEqual(resource.action, 'allowed')
                context.handler(blocked)
        self.assertEqual(blocked.action, 'blocked')
        self.assertEqual(context.options['service_workers'], 'block')
        self.assertIsNotNone(context.ws_handler)

    def test_read_only_post_navigation_holds(self):
        context = Context()
        route = Route(self.URL, 'POST')
        with self.assertRaisesRegex(Hold, 'PROVIDER_READ_REQUIRES_WRITE'):
            with self.factory(context)():
                context.handler(route)
        self.assertEqual(route.action, 'blocked')

    def test_read_only_fetch_post_and_other_methods_hold(self):
        for method in ('POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'):
            with self.subTest(method=method):
                context = Context()
                route = Route(self.URL, method, 'fetch')
                with self.assertRaisesRegex(Hold, 'PROVIDER_READ_REQUIRES_WRITE'):
                    with self.factory(context)():
                        context.handler(route)
                self.assertEqual(route.action, 'blocked')

    def test_redirect_to_other_host_holds(self):
        context = Context()
        first = Route(self.URL)
        redirected = Route('https://outside.example.invalid/redirected')
        with self.assertRaisesRegex(Hold, 'PROVIDER_HOST_BLOCKED'):
            with self.factory(context)():
                context.handler(first)
                context.handler(redirected)
        self.assertEqual((first.action, redirected.action), ('allowed', 'blocked'))

    def test_optional_block_diagnostic_does_not_change_abort(self):
        captured = []
        context = Context()
        factory = PlaywrightPageFactory(
            ('portal.example.invalid',), read_only=True,
            playwright_factory=lambda: Playwright(context),
            on_block=lambda *parts: captured.append(parts))
        bad_host = Route('https://outside.example.invalid/private?token=synthetic')
        with self.assertRaisesRegex(Hold, 'PROVIDER_HOST_BLOCKED'):
            with factory():
                context.handler(bad_host)
        self.assertEqual(bad_host.action, 'blocked')
        self.assertEqual(captured[0][0:2], ('CONTEXT_ROUTE_026', 'HOST_NOT_ALLOWED'))

    def test_optional_diagnostic_failure_still_aborts(self):
        context = Context()
        def broken(*args):
            raise RuntimeError('synthetic callback failure')
        factory = PlaywrightPageFactory(
            ('portal.example.invalid',), read_only=True,
            playwright_factory=lambda: Playwright(context), on_block=broken)
        post = Route(self.URL, 'POST', 'fetch')
        with self.assertRaisesRegex(Hold, 'PROVIDER_READ_REQUIRES_WRITE'):
            with factory():
                context.handler(post)
        self.assertEqual(post.action, 'blocked')

    def test_context_method_diagnostic(self):
        captured = []
        context = Context()
        factory = PlaywrightPageFactory(
            ('portal.example.invalid',), read_only=True,
            playwright_factory=lambda: Playwright(context),
            on_block=lambda *parts: captured.append(parts))
        post = Route(self.URL, 'POST', 'fetch')
        with self.assertRaisesRegex(Hold, 'PROVIDER_READ_REQUIRES_WRITE'):
            with factory():
                context.handler(post)
        self.assertEqual(post.action, 'blocked')
        self.assertEqual(captured[0][0:2],
                         ('CONTEXT_ROUTE_026', 'METHOD_NOT_GET'))
        self.assertEqual(captured[0][3:], ('POST', 'fetch'))

    def test_websocket_is_blocked(self):
        class Socket:
            closed = False

            def close(self):
                self.closed = True

        context = Context()
        socket = Socket()
        with self.assertRaisesRegex(Hold, 'PROVIDER_READ_CHANNEL_BLOCKED'):
            with self.factory(context)():
                context.ws_handler(socket)
        self.assertTrue(socket.closed)

    def test_readback_has_no_save(self):
        class Backend:
            reads = 0
            saves = 0

            def readback(self, invitation):
                self.reads += 1
                return 'SYNTHETIC_READBACK'

            def save(self, *args, **kwargs):
                self.saves += 1

        backend = Backend()
        guarded = GuardedProvider(backend, type('Mode', (), {'enabled': lambda self, key: False})())
        self.assertEqual(guarded.readback(object()), 'SYNTHETIC_READBACK')
        self.assertEqual((backend.reads, backend.saves), (1, 0))
        with self.assertRaisesRegex(Hold, 'PROVIDER_SAVE_DISABLED'):
            guarded.save(object(), 'YES', None, comment='', checkpoint=lambda _: None)
        self.assertEqual(backend.saves, 0)

    def test_active_mode_retains_post_and_save(self):
        context = Context()
        route = Route(self.URL, 'POST', 'fetch')
        with self.factory(context, read_only=False)():
            context.handler(route)
        self.assertEqual(route.action, 'allowed')
        self.assertNotIn('service_workers', context.options)
        backend = type('Backend', (), {'save': lambda self, *a, **k: 'SYNTHETIC_SAVED'})()
        mode = type('Mode', (), {'enabled': lambda self, key: key == 'provider_save'})()
        guarded = GuardedProvider(backend, mode)
        self.assertEqual(guarded.save(object(), 'YES', None, comment='',
                                      checkpoint=lambda _: None), 'SYNTHETIC_SAVED')


if __name__ == '__main__':
    unittest.main()
