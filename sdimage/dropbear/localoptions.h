/*
 * cctv-sd: Dropbear compile-time options (override src/default_options.h of the release).
 * Copied into the source tree by build_dropbear.sh. The camera runs the server only for
 * maintenance: root logs in with a public key, nothing else is possible.
 *
 *   auth        public key only (no password, no PAM, no blank passwords, never reads
 *               /etc/shadow: configure --disable-shadow); RSA keys >= 2048 bits
 *   forwarding  none: no TCP / unix-socket forwarding either way, no agent, no X11
 *   keys        ed25519, ecdsa (nistp256/384/521), rsa (rsa-sha2 only), FIDO sk-ed25519 /
 *               sk-ecdsa; no DSS. The host key is ed25519 (made with dropbearkey by S95ssh)
 *   kex         curve25519-sha256, plus the sntrup761x25519-sha512 post-quantum hybrid
 *               (also X25519 based, ~9 kB): OpenSSH >= 10.1 warns about every key exchange
 *               that is not post-quantum. No finite-field DH, no NIST ECDH.
 *   ciphers     chacha20-poly1305, aes128-ctr, aes256-ctr; MACs hmac-sha2-256/512
 *   not built   dbclient, sftp-server path, inetd mode, MOTD, zlib, utmp/wtmp/lastlog
 *               (configure flags), reverse DNS
 */

/* ---------------------------------------------------------------- auth */
#define DROPBEAR_SVR_PASSWORD_AUTH 0
#define DROPBEAR_SVR_PAM_AUTH 0
#define DROPBEAR_SVR_PUBKEY_AUTH 1
#define DROPBEAR_SVR_PUBKEY_OPTIONS 1      /* restrictions a maintainer adds by hand still apply */
#define MIN_RSA_KEYLEN 2048
#define MAX_AUTH_TRIES 3                   /* also -T 3 on the command line */
#define AUTH_TIMEOUT 60                    /* seconds to finish logging in */
#define MAX_UNAUTH_PER_IP 3
#define MAX_UNAUTH_CLIENTS 8

/* ---------------------------------------------------------- forwarding */
#define DROPBEAR_X11FWD 0
#define DROPBEAR_SVR_AGENTFWD 0
#define DROPBEAR_CLI_AGENTFWD 0
#define DROPBEAR_SVR_LOCALTCPFWD 0
#define DROPBEAR_SVR_REMOTETCPFWD 0
#define DROPBEAR_SVR_LOCALSTREAMFWD 0
#define DROPBEAR_SVR_REMOTESTREAMFWD 0
#define DROPBEAR_CLI_LOCALTCPFWD 0
#define DROPBEAR_CLI_REMOTETCPFWD 0
#define DROPBEAR_CLI_PROXYCMD 0
#define DROPBEAR_CLI_NETCAT 0

/* ---------------------------------------------------------- algorithms */
#define DROPBEAR_DSS 0
#define DROPBEAR_RSA 1
#define DROPBEAR_RSA_SHA1 0
#define DROPBEAR_ECDSA 1
#define DROPBEAR_ED25519 1
#define DROPBEAR_SK_KEYS 1

#define DROPBEAR_CURVE25519 1
#define DROPBEAR_SNTRUP761 1
#define DROPBEAR_MLKEM768 0
#define DROPBEAR_ECDH 0
#define DROPBEAR_DH_GROUP1 0
#define DROPBEAR_DH_GROUP14_SHA1 0
#define DROPBEAR_DH_GROUP14_SHA256 0
#define DROPBEAR_DH_GROUP16 0

#define DROPBEAR_AES128 1
#define DROPBEAR_AES256 1
#define DROPBEAR_3DES 0
#define DROPBEAR_CHACHA20POLY1305 1
#define DROPBEAR_ENABLE_CTR_MODE 1
#define DROPBEAR_ENABLE_CBC_MODE 0
#define DROPBEAR_ENABLE_GCM_MODE 0

#define DROPBEAR_SHA1_HMAC 0
#define DROPBEAR_SHA1_96_HMAC 0
#define DROPBEAR_SHA2_256_HMAC 1
#define DROPBEAR_SHA2_512_HMAC 1

/* ------------------------------------------------------------ the rest */
#define DROPBEAR_DELAY_HOSTKEY 0           /* no -R: S95ssh makes the host key */
#define INETD_MODE 0
#define NON_INETD_MODE 1
#define DROPBEAR_REEXEC 1                  /* fresh process image per connection */
#define DROPBEAR_SMALL_CODE 1
#define DROPBEAR_USER_ALGO_LIST 0
#define DROPBEAR_SFTPSERVER 0
#define DO_MOTD 0
#define DO_HOST_LOOKUP 0
#define LOG_COMMANDS 0
#define DEBUG_TRACE 0
#define DROPBEAR_PIDFILE "/var/run/dropbear.pid"
#define DEFAULT_ROOT_PATH "/usr/sbin:/usr/bin:/sbin:/bin"
#define DEFAULT_IDLE_TIMEOUT 1800          /* -I 1800 on the command line too */
#define DEFAULT_KEEPALIVE 60               /* -K 60 */
