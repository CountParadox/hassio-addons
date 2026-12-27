FROM debian:trixie-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl git jq nginx-light procps python3 ripgrep tmux \
      openssh-client nmap arp-scan tcpdump iproute2 iputils-ping mtr-tiny \
      traceroute dnsutils whois netcat-openbsd snmp \
 && rm -rf /var/lib/apt/lists/*

# Web terminal, from its official release. Not packaged in Debian trixie.
ARG TTYD_VERSION=1.7.7
RUN case "$(uname -m)" in \
      x86_64)  sum=8a217c968aba172e0dbf3f34447218dc015bc4d5e59bf51db2f2cd12b7be4f55 ;; \
      aarch64) sum=b38acadd89d1d396a0f5649aa52c539edbad07f4bc7348b27b4f4b7219dd4165 ;; \
      *) echo "unsupported architecture" >&2; exit 1 ;; \
    esac \
 && curl -fsSL -o /usr/local/bin/ttyd \
      "https://github.com/tsl0922/ttyd/releases/download/${TTYD_VERSION}/ttyd.$(uname -m)" \
 && echo "${sum}  /usr/local/bin/ttyd" | sha256sum -c - \
 && chmod 755 /usr/local/bin/ttyd

RUN useradd --uid 1000 --user-group --no-create-home --home-dir /data/claude-home \
      --shell /bin/bash agent

# Rules Claude cannot change: this folder belongs to root. run.sh rebuilds
# managed-settings.json from the copy in /etc/agent and the add-on's options.
COPY etc/managed-settings.json etc/CLAUDE.md /etc/claude-code/
COPY etc/managed-settings.json etc/nginx.conf.template etc/tmux.conf /etc/agent/
COPY bin/ /usr/local/bin/
COPY run.sh /run.sh
RUN chmod 755 /run.sh /usr/local/bin/ha-api /usr/local/bin/panel.sh /usr/local/bin/agent-loop.sh \
 && chmod 644 /etc/claude-code/* /etc/agent/*

CMD ["/run.sh"]
