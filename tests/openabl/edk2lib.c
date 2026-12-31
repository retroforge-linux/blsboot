/* SPDX-License-Identifier: GPL-3.0-or-later */
// The few functions of edk2's BaseLib and BaseMemoryLib that its libfdt calls. volatile keeps the compiler
// from turning a loop into a call to the function it is in.
typedef unsigned char      U8;
typedef unsigned int       U32;
typedef unsigned long long U64;

void *
CopyMem (void *To, const void *From, U64 Size)
{
  volatile U8       *T = To;
  const volatile U8 *F = From;

  if (T < F) {
    for (U64 Index = 0; Index < Size; Index++) {
      T[Index] = F[Index];
    }
  } else {
    while (Size--) {
      T[Size] = F[Size];
    }
  }
  return To;
}

void *
SetMem (void *To, U64 Size, U8 Value)
{
  volatile U8 *T = To;

  while (Size--) {
    *T++ = Value;
  }
  return To;
}

long long
CompareMem (const void *A, const void *B, U64 Size)
{
  const volatile U8 *Pa = A, *Pb = B;

  for (U64 Index = 0; Index < Size; Index++) {
    if (Pa[Index] != Pb[Index]) {
      return (int)Pa[Index] - Pb[Index];
    }
  }
  return 0;
}

void *
ScanMem8 (const void *In, U64 Size, U8 Value)
{
  const volatile U8 *P = In;

  for (U64 Index = 0; Index < Size; Index++) {
    if (P[Index] == Value) {
      return (void *)(P + Index);
    }
  }
  return 0;
}

U64
AsciiStrnLenS (const char *Text, U64 Max)
{
  U64 Len = 0;

  while (Text && Len < Max && ((const volatile char *)Text)[Len]) {
    Len++;
  }
  return Len;
}

U64
__AsciiStrLen (const char *Text)
{
  return AsciiStrnLenS (Text, ~0ull);
}

U32
SwapBytes32 (U32 Value)
{
  return __builtin_bswap32 (Value);
}

U64
SwapBytes64 (U64 Value)
{
  return __builtin_bswap64 (Value);
}
