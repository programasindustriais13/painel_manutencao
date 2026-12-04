"""Sincroniza o atalho de sessão legado com o registro persistente de boas-vindas."""

from django.urls import reverse


class BoasVindasTurnoMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            request.path_info in (reverse('home_redirect'), reverse('portal_select'))
            and request.user.is_authenticated
            and request.user.username != 'noturno_bladder'
            and not request.session.get('bladder_welcome_seen')
        ):
            from .decorators import user_is_operador_bladder
            if user_is_operador_bladder(request.user):
                from .services import boas_vindas_pendentes
                if not boas_vindas_pendentes(request.user):
                    request.session['bladder_welcome_seen'] = True
        return self.get_response(request)
