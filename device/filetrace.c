// Optional -Wl,--wrap=fopen for a port's own asset reads.
#include "portbridge.h"
#include <errno.h>
#include <stdio.h>
#include <string.h>

extern FILE *__real_fopen(const char *,const char *);
FILE *__wrap_fopen(const char *path,const char *mode) {
    FILE *result=__real_fopen(path,mode);
    int code=errno;
    const char *root=pb_data_dir();
    if (!result && root && mode && mode[0]=='r' && path) {
        size_t n=strlen(root);
        if (!strncmp(path,root,n)) {
            const char *relative=path+n;
            if (strncmp(relative,"pb-",3) && strncmp(relative,"test-saves/",11))
                pb_file_error(relative,code);
        } else if (!strncmp(path,"romfs:/",7)) {
            pb_file_error(path,code);
        }
    }
    errno=code;
    return result;
}
