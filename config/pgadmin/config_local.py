"""pgAdmin settings for the platform: Keycloak is the only way to sign in.

Mounted as /pgadmin4/config_local.py (pgAdmin imports it after config.py). Users sign in with
their Keycloak realm account through the confidential client PGADMIN_SSO_CLIENT_ID, which
kc-admin.sh creates with a `roles` claim (realm roles) in the ID token; only users holding
PGADMIN_REQUIRED_ROLE get in. pgAdmin creates them as ordinary users
on first sign in; start.sh makes PLATFORM_ADMIN_EMAIL a pgAdmin Administrator.

Browsers use the public Keycloak URL, server to server calls go straight to the keycloak
service so they work without public DNS or a trusted certificate.
"""

import os

_realm = os.environ["KEYCLOAK_REALM"]
_public = f"{os.environ['KEYCLOAK_PUBLIC_URL']}/realms/{_realm}/protocol/openid-connect"
_internal = f"{os.environ['KEYCLOAK_INTERNAL_URL']}/realms/{_realm}"

AUTHENTICATION_SOURCES = ["oauth2"]
OAUTH2_AUTO_CREATE_USER = True
# straight to keycloak, no pgAdmin login page
OAUTH2_AUTO_LOGIN = True
OAUTH2_CONFIG = [
    {
        "OAUTH2_NAME": "keycloak",
        "OAUTH2_DISPLAY_NAME": f"{os.environ.get('PLATFORM_NAME') or 'Platform'} sign in",
        "OAUTH2_CLIENT_ID": os.environ["PGADMIN_SSO_CLIENT_ID"],
        "OAUTH2_CLIENT_SECRET": os.environ["PGADMIN_SSO_CLIENT_SECRET"],
        "OAUTH2_AUTHORIZATION_URL": f"{_public}/auth",
        "OAUTH2_TOKEN_URL": f"{_internal}/protocol/openid-connect/token",
        # for the JWKS that verifies the ID token
        "OAUTH2_SERVER_METADATA_URL": f"{_internal}/.well-known/openid-configuration",
        "OAUTH2_API_BASE_URL": f"{_internal}/protocol/",
        "OAUTH2_USERINFO_ENDPOINT": "openid-connect/userinfo",
        "OAUTH2_SCOPE": "openid email profile",
        "OAUTH2_ICON": "fa-user-astronaut",
        "OAUTH2_BUTTON_COLOR": "#1f3a68",
        "OAUTH2_ADDITIONAL_CLAIMS": {
            "roles": [os.environ["PGADMIN_REQUIRED_ROLE"]],
        },
        "OAUTH2_LOGOUT_URL": f"{_public}/logout?post_logout_redirect_uri={{redirect_uri}}&id_token_hint={{id_token}}",
    }
]

# behind traefik (TLS terminated there): trust its X-Forwarded-* headers and secure the cookie
PROXY_X_FOR_COUNT = 1
PROXY_X_PROTO_COUNT = 1
PROXY_X_HOST_COUNT = 1
PROXY_X_PORT_COUNT = 1
SESSION_COOKIE_SECURE = True
# Flask-Security's "You must sign in to view this resource" flash (on opening any pgAdmin page
# while signed out) makes pgAdmin show its login page instead of going straight to keycloak
SECURITY_FLASH_MESSAGES = False
