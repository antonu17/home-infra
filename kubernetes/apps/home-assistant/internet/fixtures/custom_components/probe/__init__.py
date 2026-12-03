"""Unauthenticated probe for a disposable test instance only."""
from homeassistant.components.http import HomeAssistantView
from homeassistant.helpers.template import Template

class Probe(HomeAssistantView):
    url = "/probe"; name = "probe"; requires_auth = False
    async def post(self, request):
        hass = request.app["hass"]; body = await request.json()
        for call in body.get("calls", []):
            await hass.services.async_call(call["domain"], call["service"], call.get("data", {}), blocking=True)
        await hass.async_block_till_done()
        out = {}
        for key, tpl in body.get("templates", {}).items():
            try: out[key] = str(Template(tpl, hass).async_render(parse_result=False))
            except Exception as e: out[key] = "ERROR " + repr(e)
        return self.json({"states": {s.entity_id: {"state": s.state, "attributes": dict(s.attributes)} for s in hass.states.async_all()}, "templates": out})

async def async_setup(hass, config):
    hass.http.register_view(Probe()); return True
