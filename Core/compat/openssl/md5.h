#pragma once
// Bambu uses MD5 solely for file checksums. Use the iOS system implementation.
#include <CommonCrypto/CommonDigest.h>
typedef CC_MD5_CTX MD5_CTX;
#define MD5_DIGEST_LENGTH CC_MD5_DIGEST_LENGTH
#define MD5_Init CC_MD5_Init
#define MD5_Update CC_MD5_Update
#define MD5_Final CC_MD5_Final
