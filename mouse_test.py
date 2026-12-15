import pygame

pygame.init()

screen = pygame.display.set_mode((500, 200))
pygame.display.set_caption("Mouse Input Test")

running = True

while running:

    for event in pygame.event.get():

        if event.type == pygame.QUIT:
            running = False

        elif event.type == pygame.MOUSEBUTTONDOWN:
            if event.button == 1:
                print("Linksklick erkannt!")

pygame.quit()