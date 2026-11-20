from django.contrib.sessions.middleware import SessionMiddleware


class PublicCaseCsvSessionMiddleware(SessionMiddleware):
    """Keep the public CSV read independent of the visitor's stored session."""

    @staticmethod
    def _skip_session(request):
        return request.method == 'GET' and request.path == '/api/case-exhibits.csv'

    def process_request(self, request):
        if self._skip_session(request):
            # AuthenticationMiddleware requires request.session. An empty store
            # ignores the incoming cookie without loading its database session.
            request.session = self.SessionStore()
            return
        return super().process_request(request)

    def process_response(self, request, response):
        if self._skip_session(request):
            # Do not save, renew, or delete the visitor's existing session cookie.
            return response
        return super().process_response(request, response)
