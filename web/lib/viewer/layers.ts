/**
 * A render layer no camera sees. Lights and meshes on it stay in the scene
 * graph but contribute nothing and cost nothing. `visible` cannot be used for
 * this: the view modes own it.
 */
export const INACTIVE_LAYER = 31;
