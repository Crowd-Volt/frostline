/* The scene of an app, by which UIKit keeps what the app stored in it (@SceneStorage, a scene's restoration activity), and how that is
 * forgotten: by the scene host after a crash at launch, and by the start of an app that begins a test. */
#pragma once
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#define KEPT_SCENE "org.ios-linux-lab.host.scene"

/* As UIKit does for a scene that is no more: the list of the scenes it knows goes, and what is in the scene's folder (with the list
 * alone gone, the start after the next one found the old state again). Only while the app does not run: UIKit reads both at its start
 * and writes them later. Nothing else of the app BUNDLE, and of no other app. The first errno, or 0 = gone or none there. */
static inline int forgetKeptScene(const char *home, const char *bundle) {
    static const char *const folders[2]={"KnownSceneSessions",KEPT_SCENE};
    char path[1400]; int error=0;
    if (!home || home[0]!='/' || !bundle || !bundle[0] || bundle[0]=='.' || strchr(bundle,'/')) return EINVAL;
    for (int i=0;i<2;i++) {
        int n=snprintf(path,sizeof(path),"%s/Library/Saved Application State/%s.savedState/%s",home,bundle,folders[i]);
        if (n<0 || (size_t)n>=sizeof(path)) return ENAMETOOLONG;
        int fd=open(path,O_RDONLY|O_DIRECTORY|O_NOFOLLOW|O_CLOEXEC);
        DIR *d=fd<0?NULL:fdopendir(fd);
        if (!d) { int e=errno; if (fd>=0) close(fd); if (e!=ENOENT && e!=ENOTDIR && !error) error=e; continue; }
        for (struct dirent *e; (e=readdir(d));)
            if (strcmp(e->d_name,".") && strcmp(e->d_name,"..") && unlinkat(fd,e->d_name,0) && errno!=ENOENT && !error) error=errno;
        closedir(d);
    }
    return error;
}
