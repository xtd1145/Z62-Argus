/* SPDX-License-Identifier: MIT */
/* Z6 II C 1.70 native extension ABI (ported from JKWTCN/z7ii-extensions). */
#ifndef Z62_H
#define Z62_H
typedef unsigned int z62_u32;
typedef z62_u32 z72_u32;
#define Z62_ABI 1u
#define Z62_TARGET 0x01700062u

/* Valid for the lifetime of a successfully initialized module. */
struct z62_api {
    z62_u32 abi, size, target;
    z62_u32 (*system_mode)(void);
};

/* Return zero to retain the image and its BSS until power-off.
 * On failure return nonzero, with no outstanding tasks or callbacks.
 */
z62_u32 z62_main(const struct z62_api *api);
#endif
