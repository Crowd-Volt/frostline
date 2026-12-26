// The program of a sticker pack, which has no code of its own. Xcode copies one of Apple's into it; this one is ours. Like the program of every
// app extension it gives the control to Foundation, which finds the extension's class in the Info.plist.
extern int NSExtensionMain(int argc, char *argv[]);
int main(int argc, char *argv[]) { return NSExtensionMain(argc, argv); }
