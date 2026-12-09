#include <lld/Common/Driver.h>
#include <llvm/Support/raw_ostream.h>
#include <openssl/service_indicator.h>
#include <openssl/sha.h>
#include <openssl/ssl.h>

#include <cstdio>
#include <cstring>

#if !defined(OPENSSL_IS_AWSLC) || !defined(OPENSSL_THREADS)
#error "The SDK must supply threaded AWS-LC headers"
#endif

LLD_HAS_DRIVER(wasm)
#if defined(_WIN32)
LLD_HAS_DRIVER(coff)
static constexpr auto native_link = &lld::coff::link;
#elif defined(__APPLE__)
LLD_HAS_DRIVER(macho)
static constexpr auto native_link = &lld::macho::link;
#else
LLD_HAS_DRIVER(elf)
static constexpr auto native_link = &lld::elf::link;
#endif

int main() {
  if (std::strcmp(awslc_version_string(), AWSLC_VERSION_STRING) != 0) {
    std::fputs("AWS-LC headers and libcrypto have different versions\n", stderr);
    return 1;
  }

  constexpr char input[] = "kova-relocation-smoke";
  constexpr unsigned char expected[SHA256_DIGEST_LENGTH] = {
      0xc5, 0xa1, 0x53, 0xfe, 0x9e, 0x5c, 0x37, 0xcc,
      0x50, 0x94, 0x9e, 0x17, 0x5c, 0x24, 0x05, 0xfd,
      0x8c, 0xa2, 0x66, 0x67, 0xea, 0x2c, 0x7c, 0x53,
      0xcf, 0x37, 0xe0, 0xd2, 0x23, 0x7d, 0x0f, 0xb9,
  };
  unsigned char digest[SHA256_DIGEST_LENGTH];
  if (SHA256(reinterpret_cast<const unsigned char *>(input), sizeof(input) - 1,
             digest) == nullptr ||
      std::memcmp(digest, expected, sizeof(expected)) != 0) {
    std::fputs("AWS-LC SHA-256 smoke check failed\n", stderr);
    return 1;
  }

  SSL_CTX *ctx = SSL_CTX_new(TLS_method());
  if (ctx == nullptr) {
    std::fputs("AWS-LC TLS context creation failed\n", stderr);
    return 1;
  }
  SSL_CTX_free(ctx);

  std::printf("aws-lc=%s\n", awslc_version_string());
  llvm::errs() << "relocation-smoke-lld="
               << (&lld::wasm::link != nullptr && native_link != nullptr) << "\n";
  return 0;
}
