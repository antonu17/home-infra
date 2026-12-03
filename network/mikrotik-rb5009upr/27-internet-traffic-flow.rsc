# Internet-only IPFIX source. Import only after receiver VIP/source/policy checks.
# A pre-existing target is an ownership conflict; do not fan flow data elsewhere.
:local existing [/ip traffic-flow target find where dst-address=10.40.0.21 and port=2055]
:if ([:len [/ip traffic-flow target find]] > [:len $existing]) do={ :error "Existing Traffic Flow target requires review" }
:if ([:len $existing] > 1) do={ :error "Duplicate Internet IPFIX target" }
:if ([:len $existing] = 0) do={
    /ip traffic-flow target add dst-address=10.40.0.21 port=2055 version=IPFIX src-address=192.168.40.1 v9-template-refresh=20 v9-template-timeout=1m disabled=yes
    :set existing [/ip traffic-flow target find where dst-address=10.40.0.21 and port=2055]
}
/ip traffic-flow set enabled=yes interfaces=sfp-sfpplus1 active-flow-timeout=30s inactive-flow-timeout=15s packet-sampling=no
/ip traffic-flow target set $existing dst-address=10.40.0.21 port=2055 version=IPFIX src-address=192.168.40.1 v9-template-refresh=20 v9-template-timeout=1m disabled=no
