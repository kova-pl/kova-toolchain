#include <lld/Common/Driver.h>
#include <llvm/Support/raw_ostream.h>
#if defined(KOVA_SMOKE_HAS_OPENSSL)
#include <openssl/sha.h>
#endif

#include <cstdio>
#include <cstring>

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
#if defined(KOVA_SMOKE_HAS_OPENSSL)
  unsigned char digest[SHA256_DIGEST_LENGTH];
  SHA256(reinterpret_cast<const unsigned char*>("kova-relocation-smoke"),
         std::strlen("kova-relocation-smoke"), digest);
  std::printf("%02x%02x%02x%02x\n", digest[0], digest[1], digest[2], digest[3]);
  const bool openssl_ok = digest[0] == 0 && digest[1] == 0;
#else
  std::puts("openssl-smoke=disabled");
  const bool openssl_ok = true;
#endif
  llvm::errs() << "relocation-smoke-lld="
               << (&lld::wasm::link != nullptr && native_link != nullptr) << "\n";
  return openssl_ok ? 0 : 1;
}
