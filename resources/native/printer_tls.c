// SPDX-License-Identifier: MIT

#include <stdlib.h>

#include <openssl/bio.h>
#include <openssl/err.h>
#include <openssl/pem.h>
#include <openssl/ssl.h>
#include <openssl/x509v3.h>

#define MS_FTP_API __attribute__((visibility("default")))
#define MS_FTP_EOF (-1)
#define MS_FTP_ERROR (-2)

typedef struct {
    SSL_CTX *context;
    SSL_SESSION *control_session;
} MsFtpContext;

// OpenSSL processes TLS 1.3 session tickets during reads after the handshake.
// Retain tickets from the authenticated control stream for passive connections.
// See https://docs.openssl.org/3.5/man3/SSL_CTX_sess_set_get_cb/
static int save_control_session(SSL *ssl, SSL_SESSION *session) {
    MsFtpContext *owner = SSL_get_app_data(ssl);
    if (owner != NULL && SSL_SESSION_up_ref(session) == 1) {
        SSL_SESSION_free(owner->control_session);
        owner->control_session = session;
    }
    return 0;
}

static int reject_password_prompt(char *buffer, int capacity, int writing,
                                  void *userdata) {
    (void)buffer;
    (void)capacity;
    (void)writing;
    (void)userdata;
    return 0;
}

MS_FTP_API void ms_ftp_context_free(MsFtpContext *owner) {
    if (owner == NULL) return;
    SSL_SESSION_free(owner->control_session);
    SSL_CTX_free(owner->context);
    free(owner);
}

MS_FTP_API MsFtpContext *ms_ftp_context_new(const unsigned char *roots, int length) {
    if (roots == NULL || length <= 0) return NULL;
    ERR_clear_error();
    MsFtpContext *owner = calloc(1, sizeof(MsFtpContext));
    if (owner == NULL) return NULL;

    owner->context = SSL_CTX_new(TLS_client_method());
    BIO *pem = BIO_new_mem_buf(roots, length);
    STACK_OF(X509_INFO) *certs = NULL;
    if (owner->context == NULL || pem == NULL ||
        SSL_CTX_set_min_proto_version(owner->context, TLS1_2_VERSION) != 1) {
        goto error;
    }
    certs = PEM_X509_INFO_read_bio(pem, NULL, reject_password_prompt, NULL);
    if (certs == NULL || sk_X509_INFO_num(certs) == 0) goto error;
    X509_STORE *store = SSL_CTX_get_cert_store(owner->context);
    for (int i = 0; i < sk_X509_INFO_num(certs); i++) {
        X509_INFO *info = sk_X509_INFO_value(certs, i);
        if (info->x509 == NULL || info->x_pkey != NULL || info->crl != NULL ||
            X509_STORE_add_cert(store, info->x509) != 1) {
            goto error;
        }
    }

    SSL_CTX_set_verify(owner->context, SSL_VERIFY_PEER, NULL);
    SSL_CTX_set_options(owner->context, SSL_OP_NO_RENEGOTIATION);
    SSL_CTX_set_session_cache_mode(owner->context, SSL_SESS_CACHE_CLIENT |
                                                 SSL_SESS_CACHE_NO_INTERNAL_STORE);
    SSL_CTX_sess_set_new_cb(owner->context, save_control_session);

    sk_X509_INFO_pop_free(certs, X509_INFO_free);
    BIO_free(pem);
    return owner;

error:
    sk_X509_INFO_pop_free(certs, X509_INFO_free);
    BIO_free(pem);
    ms_ftp_context_free(owner);
    return NULL;
}

MS_FTP_API SSL *ms_ftp_tls_new(MsFtpContext *owner, const char *identity,
                              int control) {
    ERR_clear_error();
    SSL *ssl = SSL_new(owner->context);
    BIO *input = BIO_new(BIO_s_mem());
    BIO *output = BIO_new(BIO_s_mem());
    if (ssl == NULL || input == NULL || output == NULL) goto error;

    SSL_set_hostflags(ssl, X509_CHECK_FLAG_NO_WILDCARDS);
    if (SSL_set1_host(ssl, identity) != 1 ||
        SSL_set_tlsext_host_name(ssl, identity) != 1) {
        goto error;
    }
    if (control) {
        SSL_SESSION_free(owner->control_session);
        owner->control_session = NULL;
        SSL_set_app_data(ssl, owner);
    } else if (owner->control_session != NULL &&
               SSL_set_session(ssl, owner->control_session) != 1) {
        goto error;
    }

    BIO_set_mem_eof_return(input, -1);
    SSL_set_bio(ssl, input, output);
    SSL_set_connect_state(ssl);
    return ssl;

error:
    BIO_free(input);
    BIO_free(output);
    SSL_free(ssl);
    return NULL;
}

MS_FTP_API void ms_ftp_tls_free(SSL *ssl) {
    SSL_free(ssl);
}

MS_FTP_API int ms_ftp_tls_feed(SSL *ssl, const unsigned char *bytes, int length) {
    return BIO_write(SSL_get_rbio(ssl), bytes, length);
}

MS_FTP_API int ms_ftp_tls_drain(SSL *ssl, unsigned char *bytes, int capacity) {
    BIO *output = SSL_get_wbio(ssl);
    if (BIO_ctrl_pending(output) == 0) return 0;
    return BIO_read(output, bytes, capacity);
}

MS_FTP_API void ms_ftp_tls_input_eof(SSL *ssl) {
    BIO_set_mem_eof_return(SSL_get_rbio(ssl), 0);
}

// A memory BIO can accept outgoing TLS records immediately. A zero result
// indicates that OpenSSL needs another incoming TLS record before retrying.
static int tls_result(SSL *ssl, int result) {
    if (result > 0) return result;
    switch (SSL_get_error(ssl, result)) {
        case SSL_ERROR_WANT_READ: return 0;
        case SSL_ERROR_ZERO_RETURN: return MS_FTP_EOF;
        default: return MS_FTP_ERROR;
    }
}

MS_FTP_API int ms_ftp_tls_handshake(SSL *ssl) {
    ERR_clear_error();
    return tls_result(ssl, SSL_do_handshake(ssl));
}

MS_FTP_API int ms_ftp_tls_read(SSL *ssl, unsigned char *bytes, int capacity) {
    ERR_clear_error();
    return tls_result(ssl, SSL_read(ssl, bytes, capacity));
}

MS_FTP_API int ms_ftp_tls_write(SSL *ssl, const unsigned char *bytes, int length) {
    ERR_clear_error();
    return tls_result(ssl, SSL_write(ssl, bytes, length));
}

MS_FTP_API int ms_ftp_tls_shutdown(SSL *ssl) {
    ERR_clear_error();
    int result = SSL_shutdown(ssl);
    // SSL_shutdown returns zero after sending the close notification while
    // the peer's close notification is still outstanding.
    return result >= 0 ? 1 : tls_result(ssl, result);
}

MS_FTP_API int ms_ftp_tls_session_reused(SSL *ssl) {
    return SSL_session_reused(ssl);
}
