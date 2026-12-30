import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { mkdir, mkdtemp, rename, rm, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { LauncherProjects, serverIntegrationRoot } from "../src/launch/launcherProjects.js";

let home: string, root: string;
const catalog = () => new LauncherProjects(home, {
  registered: () => [root], instances: async () => [root], server: async () => [root],
});
async function project(path: string) {
  await Promise.all(["core/launcher","web",".vibelution"].map(name => mkdir(join(path,name),{recursive:true})));
  await writeFile(join(path,"web/package.json"),"{}");
  await writeFile(join(path,".vibelution/project.json"),JSON.stringify({projectId:"fixture"}));
}
beforeEach(async () => {
  home = await mkdtemp(join(tmpdir(),"launcher-choice-"));
  root = join(home,"sample");
  await project(root);
});
afterEach(async () => { await rm(home,{force:true,recursive:true}); });

describe("standalone launcher project catalog", () => {
  it("lists a mounted project once without silently selecting it, then restores after upgrade", async () => {
    const {projects} = await catalog().list();
    expect(projects).toHaveLength(1);
    expect(projects[0]).toMatchObject({root,source:"server",available:true,recent:false});
    expect(await catalog().restore()).toBeUndefined();
    await expect(catalog().resolveChoice(root)).rejects.toThrow();
    await catalog().remember(await catalog().resolveChoice(projects[0].id));
    await writeFile(join(root,"web/package.json"),'{"version":"2.0.0"}');
    expect(await catalog().restore()).toBe(root);
    expect((await catalog().list()).projects[0].recent).toBe(true);
  });
  it("keeps missing directories visible and refuses stale ids and identity changes", async () => {
    await catalog().remember(root);
    const id = (await catalog().list()).projects[0].id;
    await rename(root, root+"-old");
    expect(await catalog().restore()).toBeUndefined();
    expect((await catalog().list()).projects[0].available).toBe(false);
    await project(root);
    expect(await catalog().restore()).toBeUndefined();
    await expect(catalog().resolveChoice(id)).rejects.toThrow();
    await catalog().remember(root);
    await writeFile(join(root,".vibelution/project.json"),'{"projectId":"different"}');
    expect(await catalog().restore()).toBeUndefined();
  });
  it("isolates unavailable sources and damaged preferences", async () => {
    await writeFile(join(home,"last-selected-project.json"),"{");
    const offline = new LauncherProjects(home, {
      registered: () => [root], instances: async () => [], server: async () => { throw new Error("offline"); },
    });
    expect(await offline.restore()).toBeUndefined();
    expect(await offline.list()).toMatchObject({projects:[{root,available:true}],partial:true});
  });
  it("resolves only a confirmed release backlink to its stable integration root", async () => {
    const release = join(home,".local/share/vibelution-server/releases/vibe-123456abc");
    const gitdir = join(root,".git/worktrees/release");
    await mkdir(release,{recursive:true});
    await mkdir(gitdir,{recursive:true});
    await writeFile(join(release,".git"),"gitdir: "+gitdir);
    await writeFile(join(gitdir,"gitdir"),join(release,".git"));
    expect(await serverIntegrationRoot(release,home)).toBe(root);
    await writeFile(join(gitdir,"gitdir"),join(home,".git"));
    await expect(serverIntegrationRoot(release,home)).rejects.toThrow();
  });
});
