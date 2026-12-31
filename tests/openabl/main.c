/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * OpenABL's boot path (Menu/Main.c's StandardBoot) as a UEFI program of its own, for tests/boot.py: it looks
 * for something to start, installs its Device model's devicetree and starts it, with OpenABL's code unchanged.
 * There is no menu, so the Device model comes from the load options ("unset" for none). It runs on edk2, and
 * this file gives it what the bootloader does on a device.
 */
#include "Base/OablBase.h"
#include "Efi/Efi.h"
#include "Base/Memory.h"
#include "Base/Print.h"
#include "Base/Text.h"
#include "Boot/Booter.h"
#include "Efi/Abl.h"
#include "Efi/DefaultFiles.h"
#include "Efi/Handover.h"
#include "Efi/Serial.h"

#include <Protocol/OpenAblAblLib.h>

// Efi/Input.c feeds the menu.
VOID KeysMute (VOID) {}
VOID KeysPress (VOID) {}
VOID KeysIdle (VOID) {}

// The bootloader's libfdt, which build.sh compiles under these names: OpenABL has functions of its own
// called fdt_*.
INT32 q_fdt_path_offset (CONST VOID *, CONST CHAR8 *);
CONST CHAR8 *q_fdt_get_name (CONST VOID *, INT32, INT32 *);
CONST VOID *q_fdt_getprop (CONST VOID *, INT32, CONST CHAR8 *, INT32 *);
INT32 q_fdt_next_node (CONST VOID *, INT32, INT32 *);
INT32 q_fdt_first_subnode (CONST VOID *, INT32);
INT32 q_fdt_next_subnode (CONST VOID *, INT32);
INT32 q_fdt_node_offset_by_compatible (CONST VOID *, INT32, CONST CHAR8 *);
INT32 q_fdt_setprop (VOID *, INT32, CONST CHAR8 *, CONST VOID *, INT32);
INT32 q_fdt_add_subnode (VOID *, INT32, CONST CHAR8 *);

// The kernel OpenABL starts by itself in the tests is not compressed.
STATIC EFI_STATUS EFIAPI
NoInflate (
  IN CONST OPENABL_ABL_LIB_PROTOCOL *This,
  IN CONST VOID                     *In,
  IN UINTN                           InSize,
  OUT VOID                          *Out,
  IN UINTN                           OutSize,
  OUT UINTN                         *Written,
  OUT UINTN                         *Used
)
{
  return EFI_UNSUPPORTED;
}

STATIC OPENABL_ABL_LIB_PROTOCOL mAblLib = {
  NoInflate, q_fdt_path_offset, q_fdt_get_name, q_fdt_getprop, q_fdt_next_node, q_fdt_first_subnode,
  q_fdt_next_subnode, q_fdt_node_offset_by_compatible, q_fdt_setprop, q_fdt_add_subnode,
};
STATIC EFI_GUID mAblLibGuid = OPENABL_ABL_LIB_PROTOCOL_GUID;

STATIC CHAR8 mModel[128];

STATIC VOID
Log (
  IN VOID        *Context,
  IN CONST CHAR8 *Line
)
{
  SerialLog ("%s", Line);
}

STATIC VOID
BeforeStart (
  IN VOID      *Context,
  IN EFI_HANDLE Fs,
  IN BOOLEAN    OwnDevicetree
)
{
  HANDOVER_PREPARE Prepare = {.Fs = Fs, .OwnDevicetree = OwnDevicetree, .Model = mModel, .Version = ABL_VERSION};

  HandoverPrepare (&Prepare, (LOG_SINK){Log, NULL});
}

STATIC VOID
AfterReturn (IN VOID *Context)
{
  HandoverBootReturned ((LOG_SINK){Log, NULL});
}

// A device's bootloader has the drives connected by now; edk2, starting us with -kernel, has not.
STATIC VOID
ConnectDrives (VOID)
{
  for (int Pass = 0; Pass < 2; Pass++) {
    EFI_HANDLE *All   = NULL;
    UINTN       Count = 0;

    if (!EFI_ERROR (gBS->LocateHandleBuffer (AllHandles, NULL, NULL, &Count, &All))) {
      for (UINTN Index = 0; Index < Count; Index++) {
        gBS->ConnectController (All[Index], NULL, NULL, TRUE);
      }
      gBS->FreePool (All);
    }
  }
}

EFI_STATUS EFIAPI
efi_main (
  IN EFI_HANDLE        Image,
  IN EFI_SYSTEM_TABLE *SystemTable
)
{
  BOOT_SCOPE                 Scope  = {.DefaultFiles = TRUE};
  BOOT_HOST                  Host   = {.BeforeStart = BeforeStart, .AfterReturn = AfterReturn};
  EFI_HANDLE                 Handle = NULL;
  EFI_LOADED_IMAGE_PROTOCOL *Loaded;
  BOOTER                     Booter;
  CHAR8                     *Why = NULL;
  int                        Result;

  SystemTable->BootServices->InstallProtocolInterface (&Handle, &mAblLibGuid, EFI_NATIVE_INTERFACE, &mAblLib);
  UefiInit (Image, SystemTable);
  AblLibInit ();
  Loaded = GetProtocol (Image, &gEfiLoadedImageProtocolGuid);
  for (UINTN Index = 0; Loaded && Index < Loaded->LoadOptionsSize / 2 && Index < sizeof (mModel) - 1; Index++) {
    mModel[Index] = (CHAR8)((CHAR16 *)Loaded->LoadOptions)[Index];
  }
  if (AsciiStrEq (mModel, "unset")) {
    mModel[0] = 0;
  }
  ConnectDrives ();
  SerialLog ("TEST OpenABL " ABL_VERSION ", Device model \"%s\"", mModel);
  BooterNew (&Booter, "OpenABL " ABL_VERSION, 0, &Scope);
  Result = BooterBoot (&Booter, &Host, FALSE, 0, &Why);
  SerialLog ("TEST back in OpenABL: %d %s", Result, Why ? Why : "");
  gRT->ResetSystem (EfiResetShutdown, EFI_SUCCESS, 0, NULL);
  return EFI_SUCCESS;
}
