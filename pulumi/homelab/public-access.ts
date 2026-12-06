import * as pulumi from "@pulumi/pulumi";
import * as cloudflare from "@pulumi/cloudflare";
import { cloudflareAccountId, cloudflareZoneIds } from "../shared";
import { homeAssistantRecord, plexRecord } from "./dns";
import { allowAlexaLambdaPolicy } from "./alexa";

// How Home Assistant and Plex are reachable from the internet:
// Cloudflare Tunnel into the cluster, guarded by Cloudflare Access (Brazil only, plus the Alexa Lambda).

// Traefik redirects http to https, so the tunnel talks https to it. In-cluster
// hop, and Traefik's cert for these hosts isn't one the tunnel can check.
const traefik = "https://traefik.kube-system.svc.cluster.local";
const traefikOrigin = { noTlsVerify: true };

export const homeTunnel = new cloudflare.ZeroTrustTunnelCloudflared("tunnel-home", {
    accountId: cloudflareAccountId,
    configSrc: "cloudflare",
    name: "Home Network Tunnel",
}, {
    protect: true,
});

export const homeTunnelRoutes = new cloudflare.ZeroTrustTunnelCloudflaredConfig("tunnel-home-config", {
    accountId: cloudflareAccountId,
    config: {
        ingresses: [
            {
                hostname: "plex.roggeri.com.br",
                service: "http://plex.plex.svc.cluster.local:32400",
            },
            {
                hostname: "home.roggeri.com.br",
                service: "https://home.local.roggeri.com.br",
            },
            // Pocket ID at its LAN hostname: passkeys are bound to it. Public only
            // once its DNS record exists (pocketIdPublic below).
            {
                hostname: "id.local.roggeri.com.br",
                service: traefik,
                originRequest: traefikOrigin,
            },
            // agendaodonto.com (DNS in ../agendaodonto). www is redirected at the edge.
            ...["agendaodonto.com", "api.agendaodonto.com", "auth.agendaodonto.com"].map((hostname) => ({
                hostname,
                service: traefik,
                originRequest: traefikOrigin,
            })),
            {
                service: "http_status:404",
            },
        ],
    },
    source: "cloudflare",
    tunnelId: homeTunnel.id,
}, {
    protect: true,
});

// Access policies and apps.
export const allowBrazilPolicy = new cloudflare.ZeroTrustAccessPolicy("policy-allow-unauthenticated-access-from-brazil-to-home-assistant", {
    accountId: cloudflareAccountId,
    decision: "non_identity",
    includes: [
        {
            geo: {
                countryCode: "BR",
            },
        },
    ],
    name: "Allow unauthenticated access from Brazil to home assistant",
}, {
    protect: true,
});

export const allowEveryonePolicy = new cloudflare.ZeroTrustAccessPolicy("policy-allow-unauthenticated-access", {
    accountId: cloudflareAccountId,
    decision: "non_identity",
    includes: [{ everyone: {} }],
    name: "Allow unauthenticated access",
}, {
    protect: true,
});

export const blockAllPolicy = new cloudflare.ZeroTrustAccessPolicy("policy-blockall", {
    accountId: cloudflareAccountId,
    decision: "deny",
    includes: [{ everyone: {} }],
    name: "BlockAll",
    sessionDuration: "24h",
}, {
    protect: true,
});

export const homeAssistantAccessApp = new cloudflare.ZeroTrustAccessApplication("app-home-assistant", {
    accountId: cloudflareAccountId,
    appLauncherVisible: true,
    destinations: [{
        type: "public",
        uri: homeAssistantRecord.name,
    }],
    domain: homeAssistantRecord.name,
    name: "Home Assistant",
    policies: [
        {
            id: allowBrazilPolicy.id,
            precedence: 1,
        },
        {
            id: allowAlexaLambdaPolicy.id,
            precedence: 2,
        },
    ],
    sessionDuration: "1h",
    type: "self_hosted",
}, {
    protect: true,
});

export const homeAssistantOauthAccessApp = new cloudflare.ZeroTrustAccessApplication("app-home-assistant-oauth", {
    accountId: cloudflareAccountId,
    appLauncherVisible: true,
    destinations: [
        {
            type: "public",
            uri: "home.roggeri.com.br/auth/authorize",
        },
        {
            type: "public",
            uri: "home.roggeri.com.br/auth/token",
        },
    ],
    domain: "home.roggeri.com.br/auth/authorize",
    name: "Home Assistant OAuth",
    policies: [{
        id: allowEveryonePolicy.id,
        precedence: 1,
    }],
    sessionDuration: "1h",
    type: "self_hosted",
}, {
    protect: true,
});

export const plexAccessApp = new cloudflare.ZeroTrustAccessApplication("app-plex", {
    accountId: cloudflareAccountId,
    appLauncherVisible: true,
    destinations: [{
        type: "public",
        uri: plexRecord.name,
    }],
    domain: plexRecord.name,
    name: "Plex",
    policies: [{
        id: allowBrazilPolicy.id,
        precedence: 1,
    }],
    sessionDuration: "24h",
    type: "self_hosted",
}, {
    protect: true,
});

// What a hostname's CNAME points at to go through the tunnel.
export const homeTunnelTarget = homeTunnel.id.apply((id) => `${id}.cfargotunnel.com`);

// Pocket ID on the internet, for agendaodonto.com logins (the Dentist isn't on the LAN).
// Off until set: `pulumi config set pocketIdPublic true`.
// Universal SSL only covers one level (*.roggeri.com.br), so id.local.roggeri.com.br
// needs an advanced certificate, which needs Advanced Certificate Manager on the zone
// (paid). Turning this on also sends LAN logins through Cloudflare.
const pocketIdPublic = new pulumi.Config().getBoolean("pocketIdPublic") ?? false;

export const pocketIdCertificate = pocketIdPublic
    ? new cloudflare.CertificatePack("cert-id-local-roggeri-com-br", {
        zoneId: cloudflareZoneIds.roggeriComBr,
        type: "advanced",
        hosts: ["roggeri.com.br", "id.local.roggeri.com.br"],
        certificateAuthority: "lets_encrypt",
        validationMethod: "txt",
        validityDays: 90,
    })
    : undefined;

// Overrides the *.local wildcard (LAN IP) for this one host.
export const pocketIdRecord = pocketIdPublic
    ? new cloudflare.DnsRecord("dns-cname-id-local-roggeri-com-br", {
        content: homeTunnelTarget,
        name: "id.local.roggeri.com.br",
        proxied: true,
        ttl: 1,
        type: "CNAME",
        zoneId: cloudflareZoneIds.roggeriComBr,
    }, { dependsOn: pocketIdCertificate ? [pocketIdCertificate] : [] })
    : undefined;
