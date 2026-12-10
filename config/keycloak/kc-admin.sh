#!/bin/bash
# Idempotent Keycloak configuration, run inside the keycloak image (it ships kcadm.sh but not
# jq or curl) by ../../keycloak.sh. Every command can be re-run safely on every deploy.
#
#   kc-admin.sh configure
#       ensure the platform realm (and its login theme), its roles, the shared SSO client used
#       by oauth2-proxy (secret, redirect URIs for every SSO_PROTECTED_HOSTS entry, audience
#       mapper), the pgAdmin client, the heliopuddle (Files) client when FILES_ENABLED, whatever
#       the site's hooks/keycloak.sh adds, the platform admin user and the optional initial
#       user exist and are up to date.
#   kc-admin.sh create-api-client CLIENT_ID [ROLE,ROLE...]
#       create (or rotate the secret of) a confidential service-account client to use as an API
#       key, grant its service account the given realm roles (which must exist), print the secret
#       on stdout.
#   kc-admin.sh delete-api-client CLIENT_ID
set -euo pipefail

KC_URL=${KEYCLOAK_INTERNAL_URL:-http://keycloak:8080}
REALM=${KEYCLOAK_REALM:?KEYCLOAK_REALM must be set}
KCADM=/opt/keycloak/bin/kcadm.sh
export KCADM_CONFIG=/tmp/kcadm.config
# a site's hooks/keycloak.sh, mounted here by keycloak.sh
SITE_HOOK=/kc-hook.sh

function kc
{
    "$KCADM" "$@" --config "$KCADM_CONFIG"
}

# A bash string as a JSON string. Secrets go to kcadm as JSON on stdin (-f -), never as
# arguments, which anyone on the host can read with ps.
function json_string
{
    local s=$1 i c
    s=${s//\\/\\\\}
    s=${s//\"/\\\"}
    for i in {1..31}; do
        printf -v c "\\$(printf '%03o' "$i")"
        s=${s//"$c"/$(printf '\\u%04x' "$i")}
    done
    printf '"%s"' "$s"
}

# Set a user's password (not temporary), by username.
function set_password
{
    local username=$1 password=$2 id
    id=$(find_id username "$username" users -r "$REALM" -q username="$username" -q exact=true)
    kc update "users/$id/reset-password" -r "$REALM" -n -f - \
        <<< "{\"type\":\"password\",\"temporary\":false,\"value\":$(json_string "$password")}"
}

function log
{
    echo "[kc-admin] $*" >&2
}

function login
{
    local tries=0
    # the password through the environment (KC_CLI_PASSWORD), not the command line
    until KC_CLI_PASSWORD=$KEYCLOAK_ADMIN_PASSWORD kc config credentials --server "$KC_URL" --realm master \
            --user "$KEYCLOAK_ADMIN_USER" >/dev/null 2>&1; do
        tries=$((tries + 1))
        if [ $tries -ge "${KC_LOGIN_RETRIES:-30}" ]; then
            log "ERROR: could not log in to keycloak at $KC_URL as $KEYCLOAK_ADMIN_USER"
            KC_CLI_PASSWORD=$KEYCLOAK_ADMIN_PASSWORD kc config credentials --server "$KC_URL" --realm master \
                --user "$KEYCLOAK_ADMIN_USER"
            exit 1
        fi
        log "waiting for keycloak admin API at $KC_URL ($tries)..."
        sleep 10
    done
}

# id of the first object in a kcadm listing whose FIELD equals VALUE
function find_id
{
    local field=$1 value=$2
    shift 2
    local id val
    while IFS=, read -r id val; do
        if [ "$val" == "$value" ]; then
            echo "$id"
            return
        fi
    done < <(kc get "$@" --fields "id,$field" --format csv --noquotes)
}

function client_id_of
{
    find_id clientId "$1" clients -r "$REALM" -q clientId="$1"
}

function ensure_realm
{
    if kc get "realms/$REALM" --fields realm >/dev/null 2>&1; then
        log "realm $REALM exists"
    else
        log "creating realm $REALM"
        kc create realms -s realm="$REALM" -s enabled=true
    fi
    kc update "realms/$REALM" \
        -s enabled=true \
        -s displayName="${KEYCLOAK_REALM_DISPLAY_NAME:-$REALM}" \
        -s loginTheme="${KEYCLOAK_LOGIN_THEME}" \
        -s sslRequired=external \
        -s registrationAllowed=false \
        -s resetPasswordAllowed=false \
        -s bruteForceProtected=true \
        -s ssoSessionMaxLifespan="${KEYCLOAK_SSO_SESSION_MAX:-604800}" \
        -s ssoSessionIdleTimeout="${KEYCLOAK_SSO_SESSION_IDLE:-259200}" \
        -s clientSessionMaxLifespan=0 \
        -s clientSessionIdleTimeout=0 \
        -s accessTokenLifespan=300
    # client sessions (0) inherit the SSO session lifetimes above. Access tokens stay short (5 min)
    # so a disabled user loses access within one oauth2-proxy cookie refresh.
    # the master realm (keycloak admins) gets the same login page
    kc update realms/master -s loginTheme="${KEYCLOAK_LOGIN_THEME}"
}

function files_enabled
{
    case "${FILES_ENABLED,,}" in
        1|true|yes|on) return 0 ;;
        *) return 1 ;;
    esac
}

# The platform's realm roles: KEYCLOAK_REALM_ROLES, plus FILES_REALM_ROLES when Files is enabled,
# comma separated without duplicates
function platform_roles
{
    local list="$KEYCLOAK_REALM_ROLES"
    files_enabled && list+=",${FILES_REALM_ROLES:-}"
    local -A seen=()
    local -a items=()
    local role out=""
    IFS=',' read -r -a items <<< "$list"
    for role in "${items[@]}"; do
        [ -z "$role" ] && continue
        [ -n "${seen[$role]:-}" ] && continue
        seen[$role]=1
        out+="$role,"
    done
    echo "${out%,}"
}

# Create every realm role in the comma separated list that does not exist yet. Hooks use it for
# their own roles (e.g. project-scoped Files roles such as hp-writer:myproject), as service
# clients are only granted roles that exist.
#   ensure_role_list ROLE[,ROLE...]
function ensure_role_list
{
    local role
    local -a items=()
    IFS=',' read -r -a items <<< "$1"
    for role in "${items[@]}"; do
        [ -z "$role" ] && continue
        if kc get "roles/$role" -r "$REALM" >/dev/null 2>&1; then
            log "realm role $role exists"
        else
            log "creating realm role $role"
            kc create roles -r "$REALM" -s name="$role"
        fi
    done
}

function ensure_roles
{
    ensure_role_list "$(platform_roles)"
}

# Client scope that adds the SSO client to the `aud` claim of every access token issued in the
# realm. oauth2-proxy only accepts bearer JWTs whose audience includes its client id, so this
# is what lets tokens from any realm client (e.g. a service account) call protected APIs.
function ensure_audience_scope
{
    local scope_name=platform-audience scope_id mapper_id
    scope_id=$(find_id name "$scope_name" client-scopes -r "$REALM")
    if [ -z "$scope_id" ]; then
        log "creating client scope $scope_name"
        scope_id=$(kc create client-scopes -r "$REALM" -i \
            -s name="$scope_name" -s protocol=openid-connect \
            -s 'attributes."include.in.token.scope"=false' \
            -s 'attributes."display.on.consent.screen"=false')
    fi
    ensure_audience_mapper "$scope_id" audience "$SSO_CLIENT_ID"
    # heliopuddle (Files) validates bearer tokens itself and requires its client id in `aud` too
    if files_enabled; then
        ensure_audience_mapper "$scope_id" audience-heliopuddle "$HELIOPUDDLE_SSO_CLIENT_ID"
    fi
    # default for clients created from now on (e.g. API clients made in the admin console)...
    kc update "realms/$REALM/default-default-client-scopes/$scope_id" >/dev/null 2>&1 || true
    # ...and for every client that already exists
    local cid
    for cid in $(kc get clients -r "$REALM" --fields id --format csv --noquotes); do
        kc update "clients/$cid/default-client-scopes/$scope_id" -r "$REALM" >/dev/null 2>&1 || true
    done
}

# add AUDIENCE to the `aud` claim of access tokens through the client scope SCOPE_ID
function ensure_audience_mapper
{
    local scope_id=$1 name=$2 audience=$3 mapper_id
    mapper_id=$(find_id name "$name" "client-scopes/$scope_id/protocol-mappers/models" -r "$REALM")
    if [ -z "$mapper_id" ]; then
        log "creating audience mapper for $audience"
        kc create "client-scopes/$scope_id/protocol-mappers/models" -r "$REALM" \
            -s name="$name" -s protocol=openid-connect -s protocolMapper=oidc-audience-mapper \
            -s "config.\"included.client.audience\"=$audience" \
            -s 'config."access.token.claim"=true' \
            -s 'config."id.token.claim"=false' \
            -s 'config."introspection.token.claim"=true'
    fi
}

# Create the confidential client CLIENT_ID if it is missing, then (re)apply what every platform
# client has in common (client secret authentication, no implicit or password grants), its NAME,
# its SECRET when one is given, and the caller's own `-s key=value` settings. Prints its internal id.
#   ensure_client CLIENT_ID NAME SECRET [-s key=value ...]     (SECRET may be "")
function ensure_client
{
    local client=$1 name=$2 secret=$3 id args=()
    shift 3
    id=$(client_id_of "$client")
    if [ -z "$id" ]; then
        log "creating client $client"
        id=$(kc create clients -r "$REALM" -i -s clientId="$client")
    fi
    args=(-s enabled=true -s name="$name" -s protocol=openid-connect -s publicClient=false
          -s clientAuthenticatorType=client-secret -s implicitFlowEnabled=false
          -s directAccessGrantsEnabled=false)
    if [ -n "$secret" ]; then
        # merged over the client as it is, with the secret from stdin
        kc update "clients/$id" -r "$REALM" -m -f - "${args[@]}" "$@" >&2 \
            <<< "{\"secret\":$(json_string "$secret")}"
    else
        kc update "clients/$id" -r "$REALM" "${args[@]}" "$@" >&2
    fi
    echo "$id"
}

# A client whose service account calls platform APIs: an API key (create-api-client) or a
# pipeline's identity (e.g. one a site hook creates for a pipeline that updates Files). Its service account gets the realm
# ROLES (comma separated, they must exist). With SECRET the client keeps that secret; without, a
# new secret is generated (replacing any old one) and printed on stdout.
#   ensure_service_client CLIENT_ID ROLES [SECRET]
function ensure_service_client
{
    local client=$1 roles=$2 secret=${3:-} id role role_list args=()
    # check the roles first, so a mistyped one changes nothing
    IFS=',' read -r -a role_list <<< "$roles"
    for role in "${role_list[@]}"; do
        [ -z "$role" ] && continue
        if ! kc get "roles/$role" -r "$REALM" >/dev/null 2>&1; then
            log "ERROR: realm role $role does not exist, not changing client $client"
            exit 1
        fi
        args+=(--rolename "$role")
    done
    id=$(ensure_client "$client" "Service account $client" "$secret" \
        -s serviceAccountsEnabled=true -s standardFlowEnabled=false)
    if [ ${#args[@]} -gt 0 ]; then
        kc add-roles -r "$REALM" --uusername "service-account-$client" "${args[@]}"
    fi
    if [ -z "$secret" ]; then
        log "generating a new secret for $client"
        kc create "clients/$id/client-secret" -r "$REALM" >/dev/null
        kc get "clients/$id/client-secret" -r "$REALM" --fields value --format csv --noquotes
    fi
}

# Browser sign in (authorization code flow) for every app behind oauth2-proxy: a redirect URI on
# each SSO_PROTECTED_HOSTS entry.
function ensure_sso_client
{
    local redirects="" origins="" host
    IFS=',' read -r -a hosts <<< "$SSO_PROTECTED_HOSTS"
    for host in "${hosts[@]}"; do
        [ -z "$host" ] && continue
        redirects+="\"https://$host/oauth2/callback\","
        origins+="\"https://$host\","
    done
    redirects="[${redirects%,}]"
    origins="[${origins%,}]"
    log "updating SSO client $SSO_CLIENT_ID redirect URIs: $redirects"
    ensure_client "$SSO_CLIENT_ID" "Platform single sign-on (oauth2-proxy)" "$SSO_CLIENT_SECRET" \
        -s standardFlowEnabled=true -s serviceAccountsEnabled=false \
        -s "redirectUris=$redirects" -s "webOrigins=$origins" \
        -s 'attributes."pkce.code.challenge.method"=S256' \
        -s 'attributes."post.logout.redirect.uris"=+' >/dev/null
}

# pgAdmin signs users in itself (OAuth2), with its own confidential client. Its ID token and
# userinfo carry the realm roles as `roles`, which config/pgadmin/config_local.py checks.
function ensure_pgadmin_client
{
    local id mapper_id
    id=$(ensure_client "$PGADMIN_SSO_CLIENT_ID" "pgAdmin" "$PGADMIN_SSO_CLIENT_SECRET" \
        -s standardFlowEnabled=true -s serviceAccountsEnabled=false \
        -s "redirectUris=[\"$PGADMIN_PUBLIC_URL/oauth2/authorize\"]" \
        -s "webOrigins=[\"$PGADMIN_PUBLIC_URL\"]" -s rootUrl="$PGADMIN_PUBLIC_URL" \
        -s "attributes.\"post.logout.redirect.uris\"=$PGADMIN_PUBLIC_URL/*")
    mapper_id=$(find_id name realm-roles "clients/$id/protocol-mappers/models" -r "$REALM")
    if [ -z "$mapper_id" ]; then
        log "adding realm roles claim to pgAdmin client"
        kc create "clients/$id/protocol-mappers/models" -r "$REALM" \
            -s name=realm-roles -s protocol=openid-connect \
            -s protocolMapper=oidc-usermodel-realm-role-mapper \
            -s 'config."claim.name"=roles' \
            -s 'config."multivalued"=true' \
            -s 'config."jsonType.label"=String' \
            -s 'config."id.token.claim"=true' \
            -s 'config."userinfo.token.claim"=true' \
            -s 'config."access.token.claim"=false'
    fi
}

# heliopuddle (Files) signs users in itself (authorization code flow with PKCE) with its own
# confidential client, and checks the hp-* realm roles in the access token (the default `roles`
# scope puts them in realm_access.roles). Its client id is in every token's audience
# (ensure_audience_scope), so service accounts of other clients can call its API too.
function ensure_heliopuddle_client
{
    ensure_client "$HELIOPUDDLE_SSO_CLIENT_ID" "Files (heliopuddle)" "$HELIOPUDDLE_SSO_CLIENT_SECRET" \
        -s standardFlowEnabled=true -s serviceAccountsEnabled=false \
        -s "redirectUris=[\"${FILES_PUBLIC_URL}*\"]" \
        -s "webOrigins=[\"${FILES_PUBLIC_URL%/}\"]" -s rootUrl="$FILES_PUBLIC_URL" \
        -s 'attributes."pkce.code.challenge.method"=S256' \
        -s "attributes.\"post.logout.redirect.uris\"=${FILES_PUBLIC_URL}*" >/dev/null
}

# The site's own realm configuration: hooks/keycloak.sh (see docs/customising.md#hooks), sourced
# here so it can use every function above (ensure_role_list, ensure_client,
# ensure_service_client, kc ...) and the variables in KEYCLOAK_PASSTHROUGH_VARS. It runs before
# the audience scope is added to every client, so the clients it makes get it too.
function run_site_hook
{
    if [ -f "$SITE_HOOK" ]; then
        log "running the site hook hooks/keycloak.sh"
        # shellcheck disable=SC1090
        source "$SITE_HOOK"
    fi
}

# KEYCLOAK_ADMIN_REQUIRED_ROLE (User admin on the homepage) includes keycloak's realm-admin, so
# its holders can manage this realm's users, roles and clients.
function ensure_keycloak_admin_role
{
    kc add-roles -r "$REALM" --rname "$KEYCLOAK_ADMIN_REQUIRED_ROLE" --cclientid realm-management --rolename realm-admin
}

# The platform admin: every platform role (so every app, as pgAdmin Administrator via start.sh,
# and keycloak-admin to manage users and roles of this realm). The password
# is only set when the user is created, so it can be changed in Keycloak afterwards.
function ensure_platform_admin
{
    local id args=() role
    id=$(find_id username "$PLATFORM_ADMIN_USER" users -r "$REALM" -q username="$PLATFORM_ADMIN_USER" -q exact=true)
    if [ -n "$id" ]; then
        log "platform admin $PLATFORM_ADMIN_USER exists, leaving its password alone"
    else
        log "creating platform admin $PLATFORM_ADMIN_USER"
        id=$(kc create users -r "$REALM" -i -s username="$PLATFORM_ADMIN_USER" -s enabled=true \
            -s email="$PLATFORM_ADMIN_EMAIL" -s emailVerified=true \
            -s firstName=Platform -s lastName=Administrator)
        set_password "$PLATFORM_ADMIN_USER" "$PLATFORM_ADMIN_PASSWORD"
    fi
    # the email is how pgAdmin knows them, so keep it as configured
    kc update "users/$id" -r "$REALM" -s email="$PLATFORM_ADMIN_EMAIL" -s emailVerified=true
    IFS=',' read -r -a roles <<< "$(platform_roles)"
    for role in "${roles[@]}"; do [ -n "$role" ] && args+=(--rolename "$role"); done
    kc add-roles -r "$REALM" --uusername "$PLATFORM_ADMIN_USER" "${args[@]}"
}

function ensure_initial_user
{
    if [ -z "${KEYCLOAK_INITIAL_USER:-}" ]; then
        log "KEYCLOAK_INITIAL_USER not set, not creating an initial realm user"
        return
    fi
    local id
    id=$(find_id username "$KEYCLOAK_INITIAL_USER" users -r "$REALM" -q username="$KEYCLOAK_INITIAL_USER" -q exact=true)
    if [ -n "$id" ]; then
        log "initial user $KEYCLOAK_INITIAL_USER exists, leaving its password alone"
    else
        log "creating initial user $KEYCLOAK_INITIAL_USER"
        kc create users -r "$REALM" -s username="$KEYCLOAK_INITIAL_USER" -s enabled=true \
            -s email="$KEYCLOAK_INITIAL_USER@example.org" \
            -s emailVerified=true -s firstName="$KEYCLOAK_INITIAL_USER" -s lastName=user
        set_password "$KEYCLOAK_INITIAL_USER" "$KEYCLOAK_INITIAL_USER_PASSWORD"
    fi
    if [ -n "${KEYCLOAK_INITIAL_USER_ROLES:-}" ]; then
        local args=() role
        IFS=',' read -r -a roles <<< "$KEYCLOAK_INITIAL_USER_ROLES"
        for role in "${roles[@]}"; do args+=(--rolename "$role"); done
        kc add-roles -r "$REALM" --uusername "$KEYCLOAK_INITIAL_USER" "${args[@]}"
    fi
}

function delete_api_client
{
    local id
    id=$(client_id_of "$1")
    if [ -z "$id" ]; then
        log "API client $1 does not exist"
        return
    fi
    kc delete "clients/$id" -r "$REALM"
    log "deleted API client $1"
}

ACTION=${1:-configure}
login
case "$ACTION" in
    configure)
        ensure_realm
        ensure_roles
        ensure_keycloak_admin_role
        ensure_sso_client
        ensure_pgadmin_client
        if files_enabled; then
            ensure_heliopuddle_client
        fi
        run_site_hook
        ensure_audience_scope
        ensure_platform_admin
        ensure_initial_user
        log "realm $REALM configured"
        ;;
    create-api-client)
        ensure_service_client "${2:?client id required}" "${3:-}"
        ;;
    delete-api-client)
        delete_api_client "${2:?client id required}"
        ;;
    *)
        log "unknown action $ACTION"
        exit 2
        ;;
esac
