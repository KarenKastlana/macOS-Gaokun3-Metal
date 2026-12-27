// SPDX-License-Identifier: BSD-2-Clause-Patent
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define STATIC static
#define VOID void
#define EFI_SUCCESS 0
#define EFI_DEVICE_ERROR 7
#define EFI_ERROR(S) ((S) != EFI_SUCCESS)
#define SIZE_256KB (256U << 10)
#define SIZE_16MB (16U << 20)
#define MIN(A, B) ((A) < (B) ? (A) : (B))
#define Print(...) ((void)0)
typedef uint8_t UINT8;
typedef uint64_t UINT64;
typedef size_t UINTN;
typedef int EFI_STATUS;
typedef struct File EFI_FILE_PROTOCOL;
struct File {
  EFI_STATUS (*Read)(struct File *, UINTN *, void *);
  UINTN offset, calls, mode;
};
#include "UsbRead.h"

static UINT8 data[SIZE_16MB + 7];
static int readChunk(struct File *f, size_t *n, void *p) {
  assert(*n && *n <= SIZE_256KB && *n <= sizeof(data) - f->offset);
  assert(p == data + f->offset);
  if (++f->calls == 2) {
    switch (f->mode) {
      case 1: *n = 3; break;
      case 2: *n = 0; break;
      case 3: ++*n; return 0;
      case 4: return 31;
    }
  }
  memset(p, 37, *n);
  f->offset += *n;
  return EFI_SUCCESS;
}
int main(void) {
  for (unsigned mode = 0; mode < 5; ++mode) {
    struct File f = {readChunk, 0, 0, mode};
    int result = UsbReadFileBody(&f, data, sizeof(data));
    if (mode < 2) {
      assert(!result && f.offset == sizeof(data) && data[sizeof(data)-1] == 37);
    } else {
      assert(f.calls == 2 && f.offset == SIZE_256KB);
      assert(result == (mode == 4 ? 31 : EFI_DEVICE_ERROR));
    }
  }
  puts("PASS USB EFI bounded reads, short reads and firmware failures");
}
