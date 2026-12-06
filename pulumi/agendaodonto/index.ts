import * as pulumi from "@pulumi/pulumi";
import * as cloudflare from "@pulumi/cloudflare";
import * as oci from "@pulumi/oci";
import { oracleCompartmentId, labSubnet } from "../homelab/oracle/network";

// agendaodonto.com: separate project from the homelab.
// Its production VM sits in the homelab's Oracle network (homelab/oracle/network.ts).
import { cloudflareZoneIds } from "../shared";
import { homeTunnelTarget } from "../homelab/public-access";

// Production VM (Ampere A1). Its public IP is what *.agendaodonto.com points at.
export const agendaodontoProductionVm = new oci.core.Instance("agendaodonto-production-vm", {
    availabilityConfig: {
        recoveryAction: "RESTORE_INSTANCE",
    },
    availabilityDomain: "rDTj:SA-VINHEDO-1-AD-1",
    compartmentId: oracleCompartmentId,
    createVnicDetails: {
        displayName: "Agendaodonto Production Instance",
        hostnameLabel: "agendaodonto",
        privateIp: "10.0.0.10",
        subnetId: labSubnet.id,
    },
    displayName: "Agendaodonto Production Instance",
    faultDomain: "FAULT-DOMAIN-1",
    hostnameLabel: "agendaodonto",
    image: "ocid1.image.oc1.sa-vinhedo-1.aaaaaaaamgblooernxzyopfsr37jegqara4vbm7uwaqb2zp5f3tv2isjzqna",
    launchOptions: {
        bootVolumeType: "PARAVIRTUALIZED",
        firmware: "UEFI_64",
        isConsistentVolumeNamingEnabled: true,
        networkType: "PARAVIRTUALIZED",
        remoteDataVolumeType: "PARAVIRTUALIZED",
    },
    metadata: {
        ssh_authorized_keys: "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIE2hAh1V1Rir22FyZnv3Cdm3xegbXaAoWC37J9V2P8Rw",
    },
    shape: "VM.Standard.A1.Flex",
    shapeConfig: {
        baselineOcpuUtilization: "BASELINE_1_1",
        memoryInGbs: 6,
        ocpus: 1,
        vcpus: 1,
    },
    sourceDetails: {
        bootVolumeSizeInGbs: "47",
        bootVolumeVpusPerGb: "10",
        sourceId: "ocid1.image.oc1.sa-vinhedo-1.aaaaaaaamgblooernxzyopfsr37jegqara4vbm7uwaqb2zp5f3tv2isjzqna",
        sourceType: "image",
    },
    state: "RUNNING",
}, {
    protect: true,
    // Oracle adds CreatedBy/CreatedOn tags itself; not managed here.
    ignoreChanges: ["definedTags", "createVnicDetails.definedTags"],
});

// The app runs on the home k3s cluster, through the Cloudflare Tunnel
// (homelab/public-access.ts). The old root A record (Firebase Hosting) was
// protected. If `pulumi preview` shows a replace (not an update) for it, unprotect first:
//   pulumi state unprotect 'urn:pulumi:homelab::homelab::cloudflare:index/dnsRecord:DnsRecord::agendaodonto-a-root'
function tunnelRecord(resourceName: string, name: string, opts?: pulumi.CustomResourceOptions) {
    return new cloudflare.DnsRecord(resourceName, {
        content: homeTunnelTarget,
        name,
        proxied: true,
        ttl: 1,
        type: "CNAME",
        zoneId: cloudflareZoneIds.agendaodontoCom,
    }, opts);
}

// Replaces the old A record in place. Delete first: a CNAME can't sit next to an A record.
export const agendaodontoRootRecord = tunnelRecord("agendaodonto-cname-root", "agendaodonto.com", {
    aliases: [{ name: "agendaodonto-a-root" }],
    deleteBeforeReplace: true,
});
export const agendaodontoApiRecord = tunnelRecord("agendaodonto-cname-api", "api.agendaodonto.com");
export const agendaodontoAuthRecord = tunnelRecord("agendaodonto-cname-auth", "auth.agendaodonto.com");
// www only needs to be proxied: the redirect rule below answers it at the edge.
export const agendaodontoWwwRecord = tunnelRecord("agendaodonto-cname-www", "www.agendaodonto.com");

export const agendaodontoWwwRedirect = new cloudflare.Ruleset("agendaodonto-redirect-www", {
    zoneId: cloudflareZoneIds.agendaodontoCom,
    name: "www to apex",
    kind: "zone",
    phase: "http_request_dynamic_redirect",
    rules: [{
        description: "www.agendaodonto.com → agendaodonto.com",
        expression: `(http.host eq "www.agendaodonto.com")`,
        action: "redirect",
        actionParameters: {
            fromValue: {
                statusCode: 301,
                preserveQueryString: true,
                targetUrl: {
                    expression: `concat("https://agendaodonto.com", http.request.uri.path)`,
                },
            },
        },
    }],
});

// Other DNS. Staging points at Firebase Hosting; the wildcards point at servers.

export const agendaodontoWildcardRecord = new cloudflare.DnsRecord("agendaodonto-a-wildcard", {
    content: agendaodontoProductionVm.publicIp,
    name: "*.agendaodonto.com",
    ttl: 1,
    type: "A",
    zoneId: cloudflareZoneIds.agendaodontoCom,
}, {
    protect: true,
});

export const agendaodontoStagingRecord = new cloudflare.DnsRecord("agendaodonto-a-staging", {
    content: "199.36.158.100",
    name: "staging.agendaodonto.com",
    ttl: 1,
    type: "A",
    zoneId: cloudflareZoneIds.agendaodontoCom,
}, {
    protect: true,
});

export const agendaodontoStagingWildcardRecord = new cloudflare.DnsRecord("agendaodonto-a-wildcard-staging", {
    content: "134.65.26.46",
    name: "*.staging.agendaodonto.com",
    ttl: 1,
    type: "A",
    zoneId: cloudflareZoneIds.agendaodontoCom,
}, {
    protect: true,
});

export const agendaodontoGoogleVerification = new cloudflare.DnsRecord("agendaodonto-txt-google-verification", {
    content: "google-site-verification=rW-Q06WUaYpVfjgnoipfCVd9WI3IYaFphJx28iXHMpw",
    name: "agendaodonto.com",
    ttl: 1,
    type: "TXT",
    zoneId: cloudflareZoneIds.agendaodontoCom,
}, {
    protect: true,
});
